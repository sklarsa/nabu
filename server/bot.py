"""nabu conversation server: one Pipecat pipeline per WebSocket session (docs/api.md).

Device sends mic audio (16 kHz s16le mono) as binary frames; we send reply audio the same
way, plus JSON events: listening (your turn), thinking (turn over, working), speaking."""
import asyncio
from collections.abc import Sequence
from contextlib import asynccontextmanager
import functools
import json
import os
from pathlib import Path
import sys
import tomllib
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
from pydantic import BaseModel
import uvicorn
from fastapi import FastAPI, HTTPException, WebSocket
from fastapi.responses import FileResponse
from loguru import logger
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.frames.frames import (BotStartedSpeakingFrame, BotStoppedSpeakingFrame, EndFrame,
                                   Frame, InputAudioRawFrame, LLMFullResponseEndFrame,
                                   LLMFullResponseStartFrame, OutputAudioRawFrame, TTSSpeakFrame,
                                   TTSStartedFrame)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.task import PipelineParams, PipelineTask
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (LLMContextAggregatorPair,
                                                                   LLMUserAggregatorParams)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.serializers.base_serializer import FrameSerializer
from pipecat.services.openai import tts as openai_tts
from pipecat.services.openai.llm import OpenAILLMService
from pipecat.services.openai.stt import OpenAISTTService
from pipecat.services.openai.tts import OpenAITTSService
from pipecat.transports.websocket.fastapi import FastAPIWebsocketParams, FastAPIWebsocketTransport
from pipecat.turns.user_mute.always_user_mute_strategy import AlwaysUserMuteStrategy
from pipecat.utils.text.markdown_text_filter import MarkdownTextFilter

from alerts import Alert, AlertHub
from memory import ConversationMemory, VoiceState
from ota import OtaStore
from plugins import PluginRegistry, build_registry, deep_merge, resolve_env_keys

RATE = 16000
SORRY = "Sorry, something went wrong."


def load_config(path: str, local_path: str | None = None) -> dict:
    base_file = Path(path)
    with open(base_file, "rb") as f:
        c = tomllib.load(f)

    overlay: Path | None = None
    if local_path is not None:
        overlay = Path(local_path)
    elif env_local := os.environ.get("NABU_LOCAL_CONFIG"):
        overlay = Path(env_local)
    else:
        sibling = base_file.with_name("nabu.local.toml")
        if sibling.is_file():
            overlay = sibling

    if overlay is not None:
        with open(overlay, "rb") as f:
            c = deep_merge(c, tomllib.load(f))

    c["_config_dir"] = str((overlay or base_file).parent)

    for part in ("stt", "llm", "tts"):  # a service behind an API key names its variable
        if part in c and isinstance(c[part], dict):
            c[part] = resolve_env_keys(c[part], context=part)
    if isinstance(c.get("plugins"), dict):
        c["plugins"] = resolve_env_keys(c["plugins"], context="plugins")
    if isinstance(c.get("mcp"), list):
        c["mcp"] = [
            resolve_env_keys(entry, context=f"mcp[{i}]") if isinstance(entry, dict) else entry
            for i, entry in enumerate(c["mcp"])
        ]
    return c


def system_prompt(cfg: dict, now: datetime, extra_prompts: Sequence[str] = ()) -> str:
    """The LLM's system prompt with optional private/plugin additions and {now} local time."""
    llm_cfg = cfg["llm"]
    parts = [llm_cfg["system"].strip()]
    if append := llm_cfg.get("system_append"):
        if str(append).strip():
            parts.append(str(append).strip())
    if append_file := llm_cfg.get("system_append_file"):
        p = Path(append_file)
        if not p.is_absolute() and "_config_dir" in cfg:
            p = Path(cfg["_config_dir"]) / p
        text = p.read_text(encoding="utf-8").strip()
        if text:
            parts.append(text)
    for snippet in extra_prompts:
        if snippet and snippet.strip():
            parts.append(snippet.strip())

    tz = cfg.get("timezone", "UTC")
    t = now.astimezone(ZoneInfo(tz))
    stamp = f"{t:%A, %B} {t.day}, {t.year}, {t.hour % 12 or 12}:{t:%M %p} ({tz})"
    return "\n\n".join(parts).replace("{now}", stamp)


def setup_logging(log_text: bool, sink=sys.stderr):
    """Pipecat logs transcripts and replies at DEBUG: shown only when log_text is on."""
    logger.remove()
    logger.add(sink, level="DEBUG" if log_text else "INFO")


class DeviceSerializer(FrameSerializer):
    """Binary frames both ways are raw PCM; nothing else goes over the wire here. `volume`
    scales reply audio (the speaker distorts near full scale)."""

    def __init__(self, volume: float = 1.0):
        super().__init__()
        self.volume = volume

    async def serialize(self, frame: Frame):
        if not isinstance(frame, OutputAudioRawFrame):
            return None
        if self.volume == 1.0:
            return frame.audio
        pcm = np.frombuffer(frame.audio, dtype="<i2").astype(np.float32) * self.volume
        return np.clip(np.round(pcm), -32768, 32767).astype("<i2").tobytes()

    async def deserialize(self, data):
        if isinstance(data, bytes):
            return InputAudioRawFrame(audio=data, sample_rate=RATE, num_channels=1)
        return None


def event_for(frame: Frame) -> dict | None:
    if isinstance(frame, BotStartedSpeakingFrame):
        return {"type": "speaking"}
    if isinstance(frame, BotStoppedSpeakingFrame):
        return {"type": "listening"}
    return None


def encode_event(event: dict) -> str:
    return json.dumps(event, separators=(",", ":"))


class Turns:
    """The session timers the device relies on. Pipecat's own idle timer starts only once the
    bot has spoken, so these cover the rest: nothing said after opening (or after a turn that
    got no reply) ends the session after `idle_secs`; a turn that gets no reply within
    `reply_secs` gives the turn back (`listening`), so the device never sits in Thinking.
    `error()` allows one spoken apology until the bot next speaks (a broken TTS would
    otherwise apologise in a loop)."""

    def __init__(self, send, end, idle_secs: float, reply_secs: float):
        self._send, self._end = send, end
        self._idle_secs, self._reply_secs = idle_secs, reply_secs
        self._idle = self._reply = None
        self._sorry = False
        self._ending = False
        self._end_response_started = False
        self._end_saw_speech = False
        self._end_sent = False

    @property
    def ending(self) -> bool:
        return self._ending

    def request_end(self):
        self._ending = True
        self._end_response_started = False
        self._end_saw_speech = False

    def llm_response_started(self):
        if self._ending:
            self._end_response_started = True

    def speech_started(self):
        if self._ending:
            self._end_saw_speech = True

    async def llm_response_ended(self):
        if self._ending and self._end_response_started and not self._end_saw_speech:
            await self._finish()

    async def bot_stopped(self) -> bool:
        """Return True when the session is ending so the caller skips sending `listening`."""
        if self._ending:
            await self._finish()
            return True
        return False

    def opened(self):
        self._arm_idle()

    def user_started(self):
        self._cancel()

    async def user_stopped(self):
        self._cancel()
        await self._send({"type": "thinking"})
        self._reply = asyncio.create_task(self._no_reply())

    def bot_started(self):
        self._cancel()
        self._sorry = False
        if self._ending:
            self._end_saw_speech = True

    def error(self) -> bool:
        first, self._sorry = not self._sorry, True
        return first

    def closed(self):
        self._cancel()

    async def _finish(self):
        if self._end_sent:
            return
        self._end_sent = True
        self._cancel()
        logger.info("ending session on tool request")
        await self._end()

    def _arm_idle(self):
        self._idle = asyncio.create_task(self._after_idle())

    def _cancel(self):
        for t in (self._idle, self._reply):
            if t and t is not asyncio.current_task():
                t.cancel()
        self._idle = self._reply = None

    async def _after_idle(self):
        await asyncio.sleep(self._idle_secs)
        logger.info("nothing said: ending session")
        await self._end()

    async def _no_reply(self):
        await asyncio.sleep(self._reply_secs)
        if self._ending:
            await self._finish()
            return
        logger.info("turn got no reply: giving the turn back")
        await self._send({"type": "listening"})
        self._reply = None
        self._arm_idle()


class Events(FrameProcessor):
    """Last in the pipeline: turns the output transport's bot-speaking frames into events."""

    def __init__(self, send, turns: "Turns"):
        super().__init__()
        self._send, self._turns = send, turns

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMFullResponseStartFrame):
            self._turns.llm_response_started()
        elif isinstance(frame, TTSStartedFrame):
            self._turns.speech_started()
        elif isinstance(frame, BotStartedSpeakingFrame):
            self._turns.bot_started()
        elif isinstance(frame, LLMFullResponseEndFrame):
            await self._turns.llm_response_ended()
        elif isinstance(frame, BotStoppedSpeakingFrame):
            if await self._turns.bot_stopped():
                await self.push_frame(frame, direction)
                return
        if (e := event_for(frame)) is not None:
            await self._send(e)
        await self.push_frame(frame, direction)


def make_tts(T: dict) -> OpenAITTSService:
    # Pipecat checks voices against OpenAI's list; other servers have their own (or, like
    # Breeze-TTS-2, none: the voice is described in `instructions`).
    openai_tts.VALID_VOICES.setdefault(T["voice"], T["voice"])
    tts = OpenAITTSService(api_key=T.get("key", "none"), base_url=T["url"],
                           text_filters=[MarkdownTextFilter()],
                           settings=OpenAITTSService.Settings(model=T["model"], voice=T["voice"],
                                                              instructions=T.get("instructions")))
    if "extra" in T:  # fields Pipecat doesn't send, e.g. Radiance's stream_format = "audio"
        speech = tts._client.audio.speech.with_streaming_response
        speech.create = functools.partial(speech.create, extra_body=dict(T["extra"]))
    return tts


async def run_session(
    ws: WebSocket,
    cfg: dict,
    registry: PluginRegistry | None = None,
    *,
    memory: ConversationMemory | None = None,
    voice_state: VoiceState | None = None,
):
    owns_registry = registry is None
    if registry is None:
        registry = await build_registry(cfg, voice_state=voice_state)

    async def send(event: dict):
        try:
            await ws.send_text(encode_event(event))
        except Exception:
            pass  # socket already gone; the pipeline is ending

    transport = FastAPIWebsocketTransport(ws, FastAPIWebsocketParams(
        audio_in_enabled=True, audio_out_enabled=True,
        audio_in_sample_rate=RATE, audio_out_sample_rate=RATE,
        serializer=DeviceSerializer(cfg["tts"].get("volume", 1.0)), session_timeout=cfg["session_cap_secs"]))

    S_, T = cfg["stt"], dict(cfg["tts"])
    if voice_state is not None:
        if voice_state.instructions:
            T["instructions"] = voice_state.instructions
        else:
            T.pop("instructions", None)
    stt = OpenAISTTService(api_key=S_.get("key", "none"), base_url=S_["url"], model=S_["model"],
                           settings=OpenAISTTService.Settings(prompt=S_["prompt"]) if "prompt" in S_ else None)
    L = cfg["llm"]
    llm = OpenAILLMService(api_key=L["key"], base_url=L["url"], settings=OpenAILLMService.Settings(
        model=L["model"], max_tokens=L["max_tokens"], extra=dict(L.get("extra", {}))))
    tts = make_tts(T)
    unsub_voice = (
        voice_state.subscribe(lambda instr: setattr(tts._settings, "instructions", instr))
        if voice_state is not None
        else None
    )

    async def end():
        await task.queue_frame(EndFrame())

    turns = Turns(send, end, cfg["idle_secs"], cfg.get("reply_secs", 15))
    log_text = cfg.get("log_text", False)
    tool_session = registry.new_session(log_text=log_text, on_end=turns.request_end)
    if registry.tools:
        registry.register_pipecat(llm, tool_session)

    prompt = system_prompt(cfg, datetime.now(ZoneInfo("UTC")), registry.prompts)
    ctx_kwargs = {"tools": registry.pipecat_tools()} if registry.tools else {}
    initial_messages = [{"role": "system", "content": prompt}]
    if memory is not None:
        initial_messages.extend(memory.recent())
    ctx = LLMContext(initial_messages, **ctx_kwargs)
    agg = LLMContextAggregatorPair(ctx, user_params=LLMUserAggregatorParams(
        vad_analyzer=SileroVADAnalyzer(),
        user_mute_strategies=[AlwaysUserMuteStrategy()],
        user_idle_timeout=cfg["idle_secs"]))

    task = PipelineTask(Pipeline([transport.input(), stt, agg.user(), llm, tts,
                                  transport.output(), Events(send, turns), agg.assistant()]),
                        params=PipelineParams(enable_metrics=True))

    @agg.user().event_handler("on_user_turn_started")
    async def on_turn_started(_agg, *args):
        turns.user_started()

    @agg.user().event_handler("on_user_turn_stopped")
    async def on_turn_stopped(_agg, *args):
        tool_session.new_turn()
        await turns.user_stopped()

    @agg.user().event_handler("on_user_turn_idle")
    async def on_idle(_agg, *args):
        logger.info("idle: ending session")
        await task.queue_frame(EndFrame())

    @task.event_handler("on_pipeline_error")
    async def on_error(_task, frame):
        logger.warning(f"pipeline error: {frame}")
        if turns.error():
            await task.queue_frame(TTSSpeakFrame(SORRY))

    @transport.event_handler("on_session_timeout")
    async def on_cap(_t, _ws):
        logger.info("session cap: ending session")
        await task.queue_frame(EndFrame())

    await send({"type": "listening"})
    turns.opened()
    try:
        await PipelineRunner(handle_sigint=False).run(task)
    finally:
        if unsub_voice is not None:
            unsub_voice()
        if memory is not None:
            memory.save_from_messages(ctx.get_messages())
        turns.closed()
        if owns_registry:
            await registry.aclose()


class AnnounceRequest(BaseModel):
    text: str
    mode: str = "once"


def make_app(
    cfg: dict,
    registry: PluginRegistry | None = None,
    alert_hub: AlertHub | None = None,
) -> FastAPI:
    tts_cfg = cfg.get("tts") if isinstance(cfg.get("tts"), dict) else {}
    voice_state = VoiceState(tts_cfg.get("instructions"))
    memory = ConversationMemory(
        ttl_secs=float(cfg.get("memory_ttl_secs", 180)),
        max_turns=int(cfg.get("memory_max_turns", 6)),
    )
    hub = alert_hub if alert_hub is not None else AlertHub(cfg.get("tts"), voice_state=voice_state)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        owns = registry is None
        reg = registry if registry is not None else await build_registry(
            cfg, alert_hub=hub, voice_state=voice_state
        )
        app.state.registry = reg
        app.state.alert_hub = hub
        app.state.voice_state = voice_state
        app.state.memory = memory
        if reg.timer_manager is not None:
            reg.timer_manager.start_scheduler()
        try:
            yield
        finally:
            if owns:
                await reg.aclose()

    app = FastAPI(lifespan=lifespan)
    ota_store = OtaStore(cfg.get("ota_dir") or os.environ.get("NABU_OTA_DIR") or "/app/ota")
    current: dict = {}

    @app.get("/health")
    async def health():
        reg: PluginRegistry = app.state.registry
        return {"status": "ok", "tools": len(reg.tools), "errors": len(reg.errors)}

    @app.post("/announce")
    async def announce(req: AnnounceRequest):
        text = req.text.strip()
        if not text:
            raise HTTPException(status_code=400, detail="text must not be empty")
        if req.mode not in ("once", "ring"):
            raise HTTPException(status_code=400, detail="mode must be 'once' or 'ring'")
        alert = Alert(text=text, mode=req.mode)
        await hub.enqueue(alert)
        return {"id": alert.id, "devices": hub.device_count}

    @app.websocket("/device")
    async def device(ws: WebSocket):
        await hub.handle_device_ws(ws)

    @app.websocket("/alert")
    async def alert_stream(ws: WebSocket):
        await hub.handle_alert_ws(ws)

    @app.get("/ota/manifest")
    async def ota_manifest():
        info = ota_store.manifest()
        if info is None:
            raise HTTPException(status_code=404, detail="no firmware staged")
        return info

    @app.get("/ota/firmware.bin")
    async def ota_firmware():
        if ota_store.manifest() is None:
            raise HTTPException(status_code=404, detail="no firmware staged")
        return FileResponse(ota_store.firmware_path, media_type="application/octet-stream")

    @app.websocket("/session")
    async def session(ws: WebSocket):
        await ws.accept()
        old = current.pop("task", None)
        if old:  # one session at a time: the newest wins
            old.cancel()
        current["task"] = me = asyncio.current_task()
        logger.info("session open")
        try:
            await run_session(
                ws, cfg, app.state.registry,
                memory=app.state.memory, voice_state=app.state.voice_state,
            )
        except asyncio.CancelledError:
            logger.info("session replaced")
        finally:
            if current.get("task") is me:
                current.pop("task")
            try:
                await ws.close()
            except Exception:
                pass
            logger.info("session closed")

    return app


if __name__ == "__main__":
    cfg = load_config(sys.argv[1] if len(sys.argv) > 1 else "/app/nabu.toml")
    setup_logging(cfg.get("log_text", False))
    uvicorn.run(make_app(cfg), host="0.0.0.0", port=8080)
