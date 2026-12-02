"""nabu conversation server: one Pipecat pipeline per WebSocket session (docs/api.md).

Device sends mic audio (16 kHz s16le mono) as binary frames; we send reply audio the same
way, plus JSON events: listening (your turn), thinking (turn over, working), speaking."""
import asyncio
import functools
import json
import os
import sys
import tomllib
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
import uvicorn
from fastapi import FastAPI, WebSocket
from loguru import logger
from pipecat.adapters.schemas.tools_schema import ToolsSchema
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.frames.frames import (BotStartedSpeakingFrame, BotStoppedSpeakingFrame, EndFrame,
                                   Frame, InputAudioRawFrame, OutputAudioRawFrame, TTSSpeakFrame)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.task import PipelineParams, PipelineTask
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (LLMContextAggregatorPair,
                                                                   LLMUserAggregatorParams)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.serializers.base_serializer import FrameSerializer
from pipecat.services.llm_service import FunctionCallParams
from pipecat.services.openai import tts as openai_tts
from pipecat.services.openai.llm import OpenAILLMService
from pipecat.services.openai.stt import OpenAISTTService
from pipecat.services.openai.tts import OpenAITTSService
from pipecat.transports.websocket.fastapi import FastAPIWebsocketParams, FastAPIWebsocketTransport
from pipecat.turns.user_mute.always_user_mute_strategy import AlwaysUserMuteStrategy
from pipecat.utils.text.markdown_text_filter import MarkdownTextFilter

from tools import Tools

RATE = 16000
SORRY = "Sorry, something went wrong."


def load_config(path: str) -> dict:
    with open(path, "rb") as f:
        c = tomllib.load(f)
    for part in ("stt", "llm", "tts"):  # a service behind an API key names its variable
        if "key_env" in c.get(part, {}):
            c[part]["key"] = os.environ[c[part]["key_env"]]
    return c


def system_prompt(cfg: dict, now: datetime) -> str:
    """The LLM's system prompt with {now} as the local date and time (it has no clock)."""
    tz = cfg.get("timezone", "UTC")
    t = now.astimezone(ZoneInfo(tz))
    stamp = f"{t:%A, %B} {t.day}, {t.year}, {t.hour % 12 or 12}:{t:%M %p} ({tz})"
    return cfg["llm"]["system"].replace("{now}", stamp)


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

    def error(self) -> bool:
        first, self._sorry = not self._sorry, True
        return first

    def closed(self):
        self._cancel()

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
        if isinstance(frame, BotStartedSpeakingFrame):
            self._turns.bot_started()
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


async def run_session(ws: WebSocket, cfg: dict):
    async def send(event: dict):
        try:
            await ws.send_text(encode_event(event))
        except Exception:
            pass  # socket already gone; the pipeline is ending

    transport = FastAPIWebsocketTransport(ws, FastAPIWebsocketParams(
        audio_in_enabled=True, audio_out_enabled=True,
        audio_in_sample_rate=RATE, audio_out_sample_rate=RATE,
        serializer=DeviceSerializer(cfg["tts"].get("volume", 1.0)), session_timeout=cfg["session_cap_secs"]))

    S_, T = cfg["stt"], cfg["tts"]
    stt = OpenAISTTService(api_key=S_.get("key", "none"), base_url=S_["url"], model=S_["model"],
                           settings=OpenAISTTService.Settings(prompt=S_["prompt"]) if "prompt" in S_ else None)
    L = cfg["llm"]
    llm = OpenAILLMService(api_key=L["key"], base_url=L["url"], settings=OpenAILLMService.Settings(
        model=L["model"], max_tokens=L["max_tokens"], extra=dict(L.get("extra", {}))))
    tts = make_tts(T)

    S = cfg["search"]
    tools = Tools(S["url"], S.get("proxy"), S.get("results", 5))
    log_text = cfg.get("log_text", False)

    async def web_search(params: FunctionCallParams, query: str):
        """Search the web. Returns title, URL and snippet for the top results.

        Args:
            query: what to search for.
        """
        if log_text:
            logger.info(f"web_search {query!r}")
        try:
            await params.result_callback(await tools.web_search(query))
        except Exception as e:
            await params.result_callback(f"failed: {type(e).__name__}")

    async def read_page(params: FunctionCallParams, url: str):
        """Read the main text of a page that web_search returned.

        Args:
            url: a URL from a web_search result.
        """
        if log_text:
            logger.info(f"read_page {url}")
        await params.result_callback(await tools.read_page(url))

    for fn in (web_search, read_page):
        llm.register_direct_function(fn)

    ctx = LLMContext([{"role": "system", "content": system_prompt(cfg, datetime.now(ZoneInfo("UTC")))}],
                     tools=ToolsSchema(standard_tools=[web_search, read_page]))
    agg = LLMContextAggregatorPair(ctx, user_params=LLMUserAggregatorParams(
        vad_analyzer=SileroVADAnalyzer(),
        user_mute_strategies=[AlwaysUserMuteStrategy()],
        user_idle_timeout=cfg["idle_secs"]))

    async def end():
        await task.queue_frame(EndFrame())

    turns = Turns(send, end, cfg["idle_secs"], cfg.get("reply_secs", 15))
    task = PipelineTask(Pipeline([transport.input(), stt, agg.user(), llm, tts,
                                  transport.output(), Events(send, turns), agg.assistant()]),
                        params=PipelineParams(enable_metrics=True))

    @agg.user().event_handler("on_user_turn_started")
    async def on_turn_started(_agg, *args):
        turns.user_started()

    @agg.user().event_handler("on_user_turn_stopped")
    async def on_turn_stopped(_agg, *args):
        tools.new_turn()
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
        turns.closed()


def make_app(cfg: dict) -> FastAPI:
    app = FastAPI()
    current: dict = {}

    @app.websocket("/session")
    async def session(ws: WebSocket):
        await ws.accept()
        old = current.pop("task", None)
        if old:  # one session at a time: the newest wins
            old.cancel()
        current["task"] = me = asyncio.current_task()
        logger.info("session open")
        try:
            await run_session(ws, cfg)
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
