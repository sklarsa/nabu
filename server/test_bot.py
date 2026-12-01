import os
import unittest

from pipecat.frames.frames import (BotStartedSpeakingFrame, BotStoppedSpeakingFrame,
                                   InputAudioRawFrame, OutputAudioRawFrame, TextFrame)

from bot import DeviceSerializer, event_for, load_config, setup_logging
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

    async def test_other_frames_not_sent(self):
        self.assertIsNone(await DeviceSerializer().serialize(TextFrame("hi")))


class EventTest(unittest.TestCase):
    def test_bot_started_is_speaking(self):
        self.assertEqual(event_for(BotStartedSpeakingFrame()), {"type": "speaking"})

    def test_bot_stopped_is_listening(self):
        self.assertEqual(event_for(BotStoppedSpeakingFrame()), {"type": "listening"})

    def test_others_none(self):
        self.assertIsNone(event_for(TextFrame("x")))


class ConfigTest(unittest.TestCase):
    def test_config_loads(self):
        os.environ["RADIANCE_KEY"] = "k"
        c = load_config("/app/odysseus.toml")
        self.assertEqual((c["idle_secs"], c["session_cap_secs"]), (6, 300))
        self.assertEqual(c["llm"]["key"], "k")
        self.assertEqual(c["llm"]["extra"], {"reasoning_effort": "none"})
        self.assertIn("web_search", c["llm"]["system"])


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
