"""Offline tests for short-term session memory, dynamic voice style, and fast public info tools."""
import unittest

import httpx

from info_tools import (DICT_URL, FX_URL, WIKI_SEARCH_URL, WIKI_SUMMARY_URL, YAHOO_CHART_URL,
                        InfoClient)
from memory import ConversationMemory, VoiceState, register_builtin_voice_tool
from plugins import PluginRegistry


class ConversationMemoryTest(unittest.TestCase):
    def test_saves_clean_turns_trims_and_expires(self):
        clock = [100.0]
        mem = ConversationMemory(ttl_secs=180.0, max_turns=2, now_fn=lambda: clock[0])

        mem.save_from_messages([
            {"role": "system", "content": "You are Nabu."},
            {"role": "user", "content": "q1"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "1"}]},
            {"role": "tool", "content": "raw web json"},
            {"role": "assistant", "content": "a1"},
            {"role": "user", "content": "q2"},
            {"role": "assistant", "content": "a2"},
            {"role": "user", "content": [{"type": "text", "text": "q3"}]},
            {"role": "assistant", "content": "a3"},
        ])
        # Keeps last 2 turns (4 messages), stripped of system/tool frames
        self.assertEqual(mem.recent(), [
            {"role": "user", "content": "q2"},
            {"role": "assistant", "content": "a2"},
            {"role": "user", "content": "q3"},
            {"role": "assistant", "content": "a3"},
        ])

        # Expires cleanly after TTL
        clock[0] += 181.0
        self.assertEqual(mem.recent(), [])


class VoiceStateTest(unittest.IsolatedAsyncioTestCase):
    async def test_updates_and_resets_listeners(self):
        vs = VoiceState("Calm default voice.")
        seen = []
        unsub = vs.subscribe(seen.append)

        reg = PluginRegistry()
        register_builtin_voice_tool(reg, vs)
        session = reg.new_session()

        out = await session.call("set_voice_style", {"style": "Speak in a soft whisper."})
        self.assertIn("soft whisper", out)
        self.assertEqual(vs.instructions, "Speak in a soft whisper.")
        self.assertEqual(seen, ["Speak in a soft whisper."])

        out2 = await session.call("set_voice_style", {"reset": True})
        self.assertIn("reset", out2.lower())
        self.assertEqual(vs.instructions, "Calm default voice.")
        self.assertEqual(seen[-1], "Calm default voice.")

        unsub()
        vs.set_style("Pirate")
        self.assertEqual(len(seen), 2)


class InfoToolsTest(unittest.IsolatedAsyncioTestCase):
    async def test_wikipedia_direct_and_opensearch_fallback(self):
        def handler(req: httpx.Request) -> httpx.Response:
            url = str(req.url)
            if url.endswith("/Eiffel_Tower"):
                return httpx.Response(200, json={
                    "type": "standard",
                    "title": "Eiffel Tower",
                    "extract": "The Eiffel Tower is a wrought-iron lattice tower in Paris, France.",
                })
            if url.endswith("/Mercury"):
                return httpx.Response(200, json={"type": "disambiguation", "title": "Mercury", "extract": "May refer to..."})
            if url.startswith(WIKI_SEARCH_URL):
                return httpx.Response(200, json=["Mercury", ["Mercury (planet)"]])
            if url.endswith("/Mercury_%28planet%29"):
                return httpx.Response(200, json={
                    "type": "standard",
                    "title": "Mercury (planet)",
                    "extract": "Mercury is the first planet from the Sun.",
                })
            return httpx.Response(404)

        client = InfoClient(transport=httpx.MockTransport(handler))
        self.assertIn("Eiffel Tower: The Eiffel Tower is a wrought-iron", await client.wikipedia("Eiffel Tower"))
        self.assertIn("Mercury (planet): Mercury is the first planet", await client.wikipedia("Mercury"))

    async def test_currency_and_cache(self):
        calls = [0]
        clock = [1000.0]

        def handler(req: httpx.Request) -> httpx.Response:
            calls[0] += 1
            self.assertTrue(str(req.url).startswith(FX_URL))
            self.assertEqual(req.url.params["base"], "EUR")
            self.assertEqual(req.url.params["symbols"], "USD")
            return httpx.Response(200, json={"base": "EUR", "date": "2026-12-18", "rates": {"USD": 1.08}})

        client = InfoClient(transport=httpx.MockTransport(handler), now_fn=lambda: clock[0])
        out = await client.convert_currency(50, "euros", "dollars")
        self.assertEqual(out, "50.00 EUR = 54.00 USD (ECB rate 2026-12-18)")
        # Cached within 15 minutes
        await client.convert_currency(100, "EUR", "USD")
        self.assertEqual(calls[0], 1)

        # Same currency skips network
        self.assertEqual(await client.convert_currency(25, "usd", "dollars"), "25.00 USD = 25.00 USD")
        self.assertTrue((await client.convert_currency(10, "galactics", "USD")).startswith("failed:"))

    async def test_market_price_stock_and_crypto_aliases(self):
        seen = []

        def handler(req: httpx.Request) -> httpx.Response:
            seen.append(str(req.url))
            self.assertTrue(str(req.url).startswith(YAHOO_CHART_URL))
            return httpx.Response(200, json={
                "chart": {
                    "result": [{
                        "meta": {
                            "symbol": "BTC-USD",
                            "shortName": "Bitcoin USD",
                            "currency": "USD",
                            "regularMarketPrice": 102500.5,
                            "chartPreviousClose": 100000.0,
                        }
                    }]
                }
            })

        client = InfoClient(transport=httpx.MockTransport(handler))
        out = await client.get_market_price("Bitcoin")
        self.assertIn("BTC-USD", seen[0])
        self.assertEqual(out, "Bitcoin USD (BTC-USD): $102,500.50 USD, up 2.50% today.")

    async def test_news_rss_and_atom(self):
        rss_xml = """<?xml version="1.0"?>
        <rss version="2.0"><channel><title>NPR</title>
          <item><title>Rocket Launches &amp; Lands</title><description>&lt;p&gt;A reusable rocket landed cleanly.&lt;/p&gt;</description></item>
          <item><title>Second Story</title><description>More details here.</description></item>
        </channel></rss>"""

        def handler(req: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text=rss_xml)

        client = InfoClient(transport=httpx.MockTransport(handler))
        out = await client.get_news("top", count=2)
        self.assertIn("1. Rocket Launches & Lands — A reusable rocket landed cleanly.", out)
        self.assertIn("2. Second Story — More details here.", out)
        self.assertTrue((await client.get_news("mars")).startswith("failed: unknown news topic"))

    async def test_define_word(self):
        def handler(req: httpx.Request) -> httpx.Response:
            if str(req.url).endswith("/ephemeral"):
                return httpx.Response(200, json=[{
                    "word": "ephemeral",
                    "phonetic": "/ɪˈfɛm.ə.ɹəl/",
                    "meanings": [{
                        "partOfSpeech": "adjective",
                        "synonyms": ["fleeting", "transient"],
                        "definitions": [{"definition": "Lasting for a very short time."}],
                    }],
                }])
            return httpx.Response(404)

        client = InfoClient(transport=httpx.MockTransport(handler))
        out = await client.define_word("ephemeral")
        self.assertIn("ephemeral /ɪˈfɛm.ə.ɹəl/:", out)
        self.assertIn("(adjective) Lasting for a very short time.", out)
        self.assertIn("Synonyms: fleeting, transient.", out)
        self.assertIn("No dictionary entry", await client.define_word("zzzznotaword"))


if __name__ == "__main__":
    unittest.main()
