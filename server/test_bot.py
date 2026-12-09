import asyncio
import os
import unittest

from pipecat.frames.frames import (BotStartedSpeakingFrame, BotStoppedSpeakingFrame,
                                   InputAudioRawFrame, OutputAudioRawFrame, TextFrame)

from bot import DeviceSerializer, Turns, make_tts, encode_event, event_for, load_config, setup_logging, system_prompt
from datetime import datetime
from zoneinfo import ZoneInfo
from loguru import logger


class SerializerTest(unittest.IsolatedAsyncioTestCase):
    async def test_binary_in_is_16k_mono_audio(self):
        f = await DeviceSerializer().deserialize(b"\x01\x00\x02\x00")
        self.assertIsInstance(f, InputAudioRawFrame)
        self.assertEqual((f.audio, f.sample_rate, f.num_channels), (b"\x01\x00\x02\x00", 16000, 1))

    async def test_text_in_ignored(self):
        self.assertIsNone(await DeviceSerializer().deserialize('{"type":"x"}'))

    async def test_audio_out_is_raw_bytes(self):
        f = OutputAudioRawFrame(audio=b"\x07\x00", sample_rate=16000, num_channels=1)
        self.assertEqual(await DeviceSerializer().serialize(f), b"\x07\x00")

    async def test_volume_scales_audio_out(self):
        f = OutputAudioRawFrame(audio=(1000).to_bytes(2, "little", signed=True)
                                + (-30000).to_bytes(2, "little", signed=True), sample_rate=16000, num_channels=1)
        out = await DeviceSerializer(volume=0.5).serialize(f)
        self.assertEqual(out, (500).to_bytes(2, "little", signed=True) + (-15000).to_bytes(2, "little", signed=True))

    async def test_other_frames_not_sent(self):
        self.assertIsNone(await DeviceSerializer().serialize(TextFrame("hi")))


class EventTest(unittest.TestCase):
    def test_bot_started_is_speaking(self):
        self.assertEqual(event_for(BotStartedSpeakingFrame()), {"type": "speaking"})

    def test_bot_stopped_is_listening(self):
        self.assertEqual(event_for(BotStoppedSpeakingFrame()), {"type": "listening"})

    def test_events_are_compact_json(self):
        # the board matches `"type":"` byte for byte (docs/api.md)
        self.assertEqual(encode_event({"type": "listening"}), '{"type":"listening"}')

    def test_others_none(self):
        self.assertIsNone(event_for(TextFrame("x")))


class ConfigTest(unittest.TestCase):
    def test_config_loads(self):
        os.environ["RADIANCE_KEY"] = "k"
        c = load_config("/app/nabu.toml")
        self.assertEqual((c["idle_secs"], c["session_cap_secs"]), (6, 300))
        self.assertEqual(c["llm"]["key"], "k")
        self.assertEqual(c["llm"]["extra"],
                         {"extra_body": {"reasoning_effort": "low", "thinking_token_budget": 192}})
        self.assertIn("web_search", c["llm"]["system"])

    def test_any_section_can_name_its_key(self):
        import tempfile
        os.environ["SPEECH_KEY"] = "s"
        os.environ["RADIANCE_KEY"] = "k"
        with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as f:
            f.write('[stt]\nkey_env = "SPEECH_KEY"\n[llm]\nkey_env = "RADIANCE_KEY"\n[tts]\nurl = "x"\n')
        c = load_config(f.name)
        self.assertEqual((c["stt"]["key"], c["llm"]["key"]), ("s", "k"))
        self.assertNotIn("key", c["tts"])

    def test_local_overlay_merges_and_resolves_plugin_and_mcp_envs(self):
        import tempfile
        from pathlib import Path
        os.environ["RADIANCE_KEY"] = "k"
        os.environ["HA_TOKEN"] = "ha-secret"
        os.environ["CAL_TOKEN"] = "cal-secret"
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p / "nabu.toml").write_text(
                'timezone = "UTC"\n[llm]\nkey_env = "RADIANCE_KEY"\nsystem = "Base prompt."\n',
                encoding="utf-8",
            )
            (p / "nabu.local.toml").write_text(
                'timezone = "America/New_York"\n'
                '[llm]\nsystem_append = "Personal context."\n'
                '[plugins]\ndir = "/app/plugins"\n'
                '[plugins.home]\ntoken_env = "HA_TOKEN"\n'
                '[[mcp]]\nname = "cal"\nurl = "http://cal/mcp"\ntoken_env = "CAL_TOKEN"\n',
                encoding="utf-8",
            )
            c = load_config(str(p / "nabu.toml"))
            self.assertEqual(c["timezone"], "America/New_York")
            self.assertEqual(c["llm"]["system"], "Base prompt.")
            self.assertEqual(c["llm"]["system_append"], "Personal context.")
            self.assertEqual(c["plugins"]["home"]["token"], "ha-secret")
            self.assertEqual(c["mcp"][0]["token"], "cal-secret")


class PromptTest(unittest.TestCase):
    def test_now_filled_in_local_time(self):
        cfg = {"timezone": "America/New_York", "llm": {"system": "It is {now}. Be brief."}}
        now = datetime(2026, 12, 1, 21, 5, tzinfo=ZoneInfo("UTC"))
        self.assertEqual(system_prompt(cfg, now),
                         "It is Tuesday, December 1, 2026, 4:05 PM (America/New_York). Be brief.")

    def test_system_append_file_and_plugin_prompts(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p / "me.md").write_text("Home is in Boston. Today is {now}.", encoding="utf-8")
            cfg = {
                "_config_dir": tmp,
                "timezone": "America/New_York",
                "llm": {
                    "system": "Base.",
                    "system_append": "Be friendly.",
                    "system_append_file": "me.md",
                },
            }
            now = datetime(2026, 12, 1, 21, 5, tzinfo=ZoneInfo("UTC"))
            out = system_prompt(cfg, now, extra_prompts=["Use lights tool."])
            self.assertIn("Base.", out)
            self.assertIn("Be friendly.", out)
            self.assertIn("Home is in Boston. Today is Tuesday, December 1, 2026, 4:05 PM (America/New_York).", out)
            self.assertIn("Use lights tool.", out)


class LoggingTest(unittest.TestCase):
    def capture(self, log_text):
        out = []
        setup_logging(log_text, sink=out.append)
        logger.debug("Transcription: [secret]")
        logger.info("session open")
        return "".join(out)

    def test_debug_text_hidden_by_default(self):
        out = self.capture(False)
        self.assertNotIn("secret", out)
        self.assertIn("session open", out)

    def test_debug_text_shown_with_log_text(self):
        self.assertIn("secret", self.capture(True))


if __name__ == "__main__":
    unittest.main()


class TurnsTest(unittest.IsolatedAsyncioTestCase):
    """Session timers the device depends on: close when nothing is said, and never leave the
    device in Thinking when a turn produces no reply."""

    def turns(self):
        self.events, self.ended = [], 0

        async def send(e):
            self.events.append(e["type"])

        async def end():
            self.ended += 1

        return Turns(send, end, idle_secs=0.05, reply_secs=0.1)

    async def test_silence_after_open_ends(self):
        t = self.turns()
        t.opened()
        await asyncio.sleep(0.08)
        self.assertEqual(self.ended, 1)

    async def test_speech_cancels_idle(self):
        t = self.turns()
        t.opened()
        t.user_started()
        await asyncio.sleep(0.08)
        self.assertEqual(self.ended, 0)

    async def test_turn_without_reply_gives_turn_back_then_ends(self):
        t = self.turns()
        t.opened()
        t.user_started()
        await t.user_stopped()
        await asyncio.sleep(0.12)
        self.assertEqual(self.events, ["thinking", "listening"])
        self.assertEqual(self.ended, 0)
        await asyncio.sleep(0.08)
        self.assertEqual(self.ended, 1)

    async def test_reply_cancels_wait(self):
        t = self.turns()
        t.user_started()
        await t.user_stopped()
        t.bot_started()
        await asyncio.sleep(0.2)
        self.assertEqual((self.events, self.ended), (["thinking"], 0))

    async def test_sorry_once_until_bot_speaks(self):
        t = self.turns()
        self.assertEqual([t.error(), t.error(), t.error()], [True, False, False])
        t.bot_started()
        self.assertTrue(t.error())

    async def test_closed_cancels_timers(self):
        t = self.turns()
        t.opened()
        t.closed()
        await asyncio.sleep(0.08)
        self.assertEqual(self.ended, 0)


class TtsTest(unittest.IsolatedAsyncioTestCase):
    async def test_extra_fields_reach_the_speech_request(self):
        import json
        import httpx
        sent = []

        def server(request):
            sent.append(json.loads(request.content))
            return httpx.Response(200, content=b"\0\0" * 480)

        tts = make_tts({"url": "http://tts/v1", "model": "breeze-tts2", "voice": "default",
                        "instructions": "calm", "extra": {"stream_format": "audio"}})
        tts._client._client = httpx.AsyncClient(transport=httpx.MockTransport(server))
        tts._sample_rate = 24000
        [f async for f in tts.run_tts("Hello.", "c1")]
        self.assertEqual(sent[0]["stream_format"], "audio")
        self.assertEqual(sent[0]["instructions"], "calm")


class AppHealthTest(unittest.IsolatedAsyncioTestCase):
    async def test_lifespan_builds_registry_and_health_reports_counts(self):
        import httpx
        from bot import make_app

        app = make_app({"search": {"url": "http://search:8080"}})
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
                r = await c.get("/health")
                self.assertEqual(r.status_code, 200)
                self.assertEqual(r.json(), {"status": "ok", "tools": 2, "errors": 0})
