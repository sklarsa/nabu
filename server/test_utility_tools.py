"""Tests for built-in utility tools: conversions, world clock, date math, and end_conversation."""
import asyncio
from datetime import datetime
import math
import os
import unittest
from zoneinfo import ZoneInfo

from pipecat.adapters.llm.services.open_ai_adapter import OpenAILLMAdapter
from pipecat.frames.frames import (BotStartedSpeakingFrame, BotStoppedSpeakingFrame,
                                   LLMFullResponseEndFrame, LLMFullResponseStartFrame,
                                   TTSStartedFrame)
from pipecat.processors.frame_processor import FrameDirection

from bot import Events, Turns, load_config
from plugins import PluginRegistry, build_registry
from utility_tools import convert_units, make_date_math, make_world_clock, register_builtin_utility_tools


class ConversionTest(unittest.TestCase):
    def test_temperature(self):
        self.assertEqual(convert_units(350, "F", "C"), "350 F = 176.67 C")
        self.assertEqual(convert_units(0, "degrees Celsius", "degrees Fahrenheit"), "0 C = 32 F")
        self.assertEqual(convert_units(-40, "°F", "°C"), "-40 F = -40 C")
        self.assertEqual(convert_units(0, "C", "K"), "0 C = 273.15 K")

    def test_length_mass_volume_speed_data(self):
        self.assertEqual(convert_units(5, "miles", "km"), "5 mi = 8.05 km")
        self.assertEqual(convert_units(10, "lbs", "kg"), "10 lb = 4.54 kg")
        self.assertEqual(convert_units(1, "gallon", "liters"), "1 gallon = 3.79 L")
        self.assertEqual(convert_units(100, "km/h", "mph"), "100 km/h = 62.14 mph")
        self.assertEqual(convert_units(1, "B", "b"), "1 bytes = 8 bits")
        self.assertEqual(convert_units(1, "GiB", "MB"), "1 GiB = 1073.74 MB")
        self.assertEqual(convert_units(1, "acre", "sq ft"), "1 acres = 43560 sq ft")
        self.assertEqual(convert_units(180, "deg", "rad"), "180 deg = 3.14 rad")

    def test_cooking_volume_weight_with_ingredient(self):
        self.assertEqual(convert_units(1, "cup", "g", ingredient="flour"), "1 cup all-purpose flour = 120 g")
        self.assertEqual(convert_units(200, "grams", "cups", ingredient="sugar"), "200 g granulated sugar = 1 cup")
        self.assertEqual(convert_units(1, "stick", "grams"), "1 stick butter = 113.5 g")
        self.assertEqual(convert_units(2, "sticks", "cups"), "2 stick = 1 cup")

    def test_errors(self):
        self.assertTrue(convert_units(10, "furlongs", "m").startswith("failed: unknown unit"))
        self.assertTrue(convert_units(10, "km", "kg").startswith("failed: cannot convert"))
        self.assertTrue(convert_units(1, "cup", "grams").startswith("failed: cannot convert"))
        self.assertTrue(convert_units(1, "cup", "grams", ingredient="unobtanium").startswith("failed: unknown ingredient"))
        self.assertTrue(convert_units(math.nan, "m", "ft").startswith("failed:"))


class WorldClockTest(unittest.TestCase):
    def test_cities_abbreviations_and_dst(self):
        # Winter: 2026-12-18 17:30 UTC -> 12:30 PM EST (UTC-5), Tokyo 2:30 AM JST (UTC+9, +14h)
        winter = lambda: datetime(2026, 12, 18, 17, 30, tzinfo=ZoneInfo("UTC"))
        wc = make_world_clock("America/New_York", now_fn=winter)

        tokyo = wc("Tokyo")
        self.assertIn("Asia/Tokyo", tokyo)
        self.assertIn("Saturday, December 19, 2026, 2:30 AM", tokyo)
        self.assertIn("14 hours ahead of America/New_York", tokyo)

        london = wc("London")
        self.assertIn("Europe/London", london)
        self.assertIn("5:30 PM", london)
        self.assertIn("5 hours ahead of America/New_York", london)

        # Half-hour offset & IANA leaf fallback
        mumbai = wc("Mumbai")
        self.assertIn("UTC+5:30", mumbai)
        self.assertIn("10 hours 30 minutes ahead", mumbai)
        self.assertIn("Asia/Kathmandu", wc("Kathmandu"))

        # Abbreviation and case-insensitive IANA
        self.assertIn("America/Los_Angeles", wc("PST"))
        self.assertIn("Europe/Paris", wc("europe/paris"))

        # Summer DST check: 2026-07-01 16:00 UTC -> New York EDT (UTC-4), Tokyo JST (UTC+9, +13h)
        summer = lambda: datetime(2026, 7, 1, 16, 0, tzinfo=ZoneInfo("UTC"))
        wc_summer = make_world_clock("America/New_York", now_fn=summer)
        self.assertIn("13 hours ahead of America/New_York", wc_summer("Tokyo"))

    def test_unknown_location(self):
        wc = make_world_clock("UTC")
        self.assertTrue(wc("Atlantis").startswith("failed: unknown location"))


class DateMathTest(unittest.TestCase):
    def setUp(self):
        # Friday, December 18, 2026 in America/New_York
        self.now = lambda: datetime(2026, 12, 18, 17, 0, tzinfo=ZoneInfo("UTC"))
        self.dm = make_date_math("America/New_York", now_fn=self.now)

    def test_diff_future_past_and_yearless_rollover(self):
        xmas = self.dm("diff", "today", "2026-12-25")
        self.assertIn("7 days (1 week)", xmas)
        self.assertIn("5 weekdays", xmas)
        self.assertIn("Friday, December 25, 2026", xmas)

        past = self.dm("diff", "today", "2026-12-08")
        self.assertIn("10 days (1 week, 3 days) earlier / ago", past)

        # Yearless date already passed this year rolls to next year when diffing from today
        july4 = self.dm("diff", "today", "July 4")
        self.assertIn("2027-07-04", july4)
        self.assertIn("198 days", july4)

        self.assertIn("0 days (same date)", self.dm("diff", "today", "today"))

    def test_add_and_month_clamping(self):
        self.assertEqual(self.dm("add", "today", days=10), "Monday, December 28, 2026 (2026-12-28)")
        self.assertEqual(self.dm("add", "2026-01-31", months=1), "Saturday, February 28, 2026 (2026-02-28)")
        self.assertEqual(self.dm("add", "2024-02-29", years=1), "Friday, February 28, 2025 (2025-02-28)")
        self.assertEqual(self.dm("add", "today", weeks=-2), "Friday, December 4, 2026 (2026-12-04)")

    def test_info_and_errors(self):
        info = self.dm("info", "2026-12-25")
        self.assertIn("Friday, December 25, 2026", info)
        self.assertIn("in 7 days", info)
        self.assertIn("ISO week 52", info)

        self.assertTrue(self.dm("diff", "today").startswith("failed:"))
        self.assertTrue(self.dm("info", "not-a-date").startswith("failed:"))


class EndConversationPipelineTest(unittest.IsolatedAsyncioTestCase):
    def _make_events(self):
        events, ended = [], 0

        async def send(e):
            events.append(e["type"])

        async def end():
            nonlocal ended
            ended += 1

        turns = Turns(send, end, idle_secs=1.0, reply_secs=0.08)
        proc = Events(send, turns)
        return proc, turns, events, lambda: ended

    async def test_ends_right_after_spoken_signoff_without_listening(self):
        proc, turns, events, ended = self._make_events()
        reg = PluginRegistry()
        register_builtin_utility_tools(reg, {"timezone": "UTC"},
                                       {"conversions": False, "time": False, "end_session": True})
        session = reg.new_session(on_end=turns.request_end)

        await turns.user_stopped()
        res = await session.call("end_conversation")
        self.assertIn("end", res.lower())
        self.assertTrue(session.end_requested)
        self.assertTrue(turns.ending)

        # Follow-up LLM says "Goodbye." -> TTS starts -> Bot speaks -> LLM response ends -> Bot stops
        await proc.process_frame(LLMFullResponseStartFrame(), FrameDirection.DOWNSTREAM)
        await proc.process_frame(TTSStartedFrame(), FrameDirection.DOWNSTREAM)
        await proc.process_frame(BotStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        await proc.process_frame(LLMFullResponseEndFrame(), FrameDirection.DOWNSTREAM)
        self.assertEqual(ended(), 0)  # still speaking!

        await proc.process_frame(BotStoppedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        self.assertEqual(ended(), 1)
        self.assertEqual(events, ["thinking", "speaking"])  # never re-entered listening

    async def test_ends_immediately_when_llm_stays_silent(self):
        proc, turns, events, ended = self._make_events()
        await turns.user_stopped()
        turns.request_end()

        await proc.process_frame(LLMFullResponseStartFrame(), FrameDirection.DOWNSTREAM)
        await proc.process_frame(LLMFullResponseEndFrame(), FrameDirection.DOWNSTREAM)
        self.assertEqual(ended(), 1)
        self.assertEqual(events, ["thinking"])

    async def test_no_reply_timeout_ends_when_ending_requested(self):
        _, turns, events, ended = self._make_events()
        await turns.user_stopped()
        turns.request_end()
        await asyncio.sleep(0.12)
        self.assertEqual(ended(), 1)
        self.assertEqual(events, ["thinking"])


class BuiltinsRegistryTest(unittest.IsolatedAsyncioTestCase):
    async def test_nabu_toml_registers_all_builtin_tools_and_valid_schemas(self):
        os.environ["RADIANCE_KEY"] = "k"
        cfg = load_config("/app/nabu.toml")
        reg = await build_registry(cfg)
        self.addAsyncCleanup(reg.aclose)

        names = [t.name for t in reg.tools]
        self.assertEqual(names, [
            "web_search", "read_page", "convert_units", "world_clock", "date_math",
            "end_conversation", "get_weather", "set_timer", "check_timers", "modify_timer",
            "set_voice_style", "wikipedia", "convert_currency", "get_market_price",
            "get_news", "define_word", "get_sports", "get_tides", "manage_list", "read_list",
        ])
        self.assertEqual(reg.errors, [])
        self.assertEqual(len(reg.prompts), 13)

        # Pipecat -> OpenAI schema conversion succeeds cleanly
        formatted = OpenAILLMAdapter().to_provider_tools_format(reg.pipecat_tools())
        self.assertEqual([t["function"]["name"] for t in formatted], names)

    async def test_individual_builtin_toggles(self):
        reg = await build_registry({
            "timezone": "America/New_York",
            "builtins": {"conversions": True, "time": False, "end_session": False,
                         "weather": False, "timers": False, "voice_style": False,
                         "wikipedia": False, "finance": False, "news": False, "dictionary": False,
                         "sports": False, "tides": False, "lists": False},
        })
        self.assertEqual([t.name for t in reg.tools], ["convert_units"])

        reg_off = await build_registry({"builtins": {"enabled": False}})
        self.assertEqual(reg_off.tools, [])


if __name__ == "__main__":
    unittest.main()
