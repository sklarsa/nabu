"""Fast, API-key-free public info tools for nabu (all routed through the egress proxy):
- `wikipedia`: instant Wikimedia REST summaries (~150 ms)
- `convert_currency`: live ECB/Frankfurter FX rates (cached 15 min)
- `get_market_price`: live stock, ETF, index, and crypto quotes (Yahoo Finance)
- `get_news`: clean RSS/Atom headlines (NPR, BBC, Hacker News, ESPN, or custom feeds)
- `define_word`: definitions, phonetics, and synonyms (Free Dictionary API)
"""
from __future__ import annotations

from collections.abc import Callable
import html
import math
import re
import time
from typing import Any
from urllib.parse import quote
import xml.etree.ElementTree as ET

import httpx

from plugins import PluginRegistry

TIMEOUT = 5.0
_UA = "nabu-voice-assistant/1.0 (local home assistant)"

WIKI_SUMMARY_URL = "https://en.wikipedia.org/api/rest_v1/page/summary"
WIKI_SEARCH_URL = "https://en.wikipedia.org/w/api.php"
FX_URL = "https://api.frankfurter.dev/v1/latest"
YAHOO_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart"
DICT_URL = "https://api.dictionaryapi.dev/api/v2/entries/en"

DEFAULT_NEWS_FEEDS: dict[str, str] = {
    "top": "https://feeds.npr.org/1001/rss.xml",
    "world": "https://feeds.bbci.co.uk/news/world/rss.xml",
    "tech": "https://hnrss.org/frontpage?count=10",
    "science": "https://feeds.npr.org/1007/rss.xml",
    "business": "https://feeds.npr.org/1006/rss.xml",
    "sports": "https://www.espn.com/espn/rss/news",
}

_NEWS_ALIASES: dict[str, str] = {
    "general": "top",
    "headlines": "top",
    "news": "top",
    "us": "top",
    "technology": "tech",
    "hacker news": "tech",
    "hn": "tech",
    "finance": "business",
    "markets": "business",
    "international": "world",
}

_CURRENCY_ALIASES: dict[str, str] = {
    "usd": "USD", "dollar": "USD", "dollars": "USD", "us dollar": "USD", "us dollars": "USD", "$": "USD",
    "eur": "EUR", "euro": "EUR", "euros": "EUR", "€": "EUR",
    "gbp": "GBP", "pound": "GBP", "pounds": "GBP", "british pound": "GBP", "british pounds": "GBP", "£": "GBP",
    "jpy": "JPY", "yen": "JPY", "japanese yen": "JPY", "¥": "JPY",
    "cad": "CAD", "canadian dollar": "CAD", "canadian dollars": "CAD",
    "aud": "AUD", "australian dollar": "AUD", "australian dollars": "AUD",
    "chf": "CHF", "franc": "CHF", "francs": "CHF", "swiss franc": "CHF", "swiss francs": "CHF",
    "mxn": "MXN", "peso": "MXN", "pesos": "MXN", "mexican peso": "MXN", "mexican pesos": "MXN",
    "inr": "INR", "rupee": "INR", "rupees": "INR", "indian rupee": "INR",
    "cny": "CNY", "yuan": "CNY", "rmb": "CNY", "renminbi": "CNY",
    "krw": "KRW", "won": "KRW", "korean won": "KRW",
    "brl": "BRL", "real": "BRL", "reais": "BRL", "brazilian real": "BRL",
    "nzd": "NZD", "sgd": "SGD", "hkd": "HKD", "sek": "SEK", "nok": "NOK", "dkk": "DKK",
    "pln": "PLN", "czk": "CZK", "huf": "HUF", "try": "TRY", "zar": "ZAR", "ils": "ILS",
    "thb": "THB", "php": "PHP", "idr": "IDR", "myr": "MYR", "isk": "ISK", "ron": "RON",
}

_SYMBOL_ALIASES: dict[str, str] = {
    "bitcoin": "BTC-USD", "btc": "BTC-USD",
    "ethereum": "ETH-USD", "ether": "ETH-USD", "eth": "ETH-USD",
    "solana": "SOL-USD", "sol": "SOL-USD",
    "dogecoin": "DOGE-USD", "doge": "DOGE-USD",
    "xrp": "XRP-USD",
    "apple": "AAPL", "nvidia": "NVDA", "microsoft": "MSFT", "tesla": "TSLA",
    "amazon": "AMZN", "google": "GOOGL", "alphabet": "GOOGL", "meta": "META",
    "netflix": "NFLX", "amd": "AMD", "intel": "INTC", "berkshire": "BRK-B",
    "s&p": "^GSPC", "s&p 500": "^GSPC", "sp500": "^GSPC", "sp 500": "^GSPC",
    "dow": "^DJI", "dow jones": "^DJI",
    "nasdaq": "^IXIC", "nasdaq 100": "^NDX", "russell 2000": "^RUT",
    "gold": "GC=F", "silver": "SI=F", "oil": "CL=F",
}


def _strip_html(text: str) -> str:
    clean = re.sub(r"<[^>]+>", " ", text)
    clean = html.unescape(clean)
    return re.sub(r"\s+", " ", clean).strip()


def _parse_feed_items(xml_text: str, count: int) -> list[tuple[str, str]]:
    """Parse RSS 2.0 or Atom XML into up to `count` (title, description) tuples."""
    root = ET.fromstring(xml_text)
    items: list[tuple[str, str]] = []

    # RSS 2.0: channel/item
    rss_items = root.findall(".//item")
    if rss_items:
        for item in rss_items[:count]:
            title = _strip_html(item.findtext("title") or "")
            desc = _strip_html(item.findtext("description") or "")
            if title:
                items.append((title, desc))
        return items

    # Atom: {ns}entry or entry
    for entry in root.iter():
        if entry.tag.endswith("}entry") or entry.tag == "entry":
            title = ""
            desc = ""
            for child in entry:
                if child.tag.endswith("}title") or child.tag == "title":
                    title = _strip_html(child.text or "")
                elif child.tag.endswith("}summary") or child.tag == "summary":
                    desc = _strip_html(child.text or "")
            if title:
                items.append((title, desc))
                if len(items) >= count:
                    break
    return items


def _resolve_currency(raw: str) -> str | None:
    s = re.sub(r"\s+", " ", raw.strip().lower())
    if s in _CURRENCY_ALIASES:
        return _CURRENCY_ALIASES[s]
    if re.fullmatch(r"[a-z]{3}", s):
        return s.upper()
    return None


def _resolve_symbol(raw: str) -> str:
    s = re.sub(r"\s+", " ", raw.strip())
    low = s.lower()
    if low in _SYMBOL_ALIASES:
        return _SYMBOL_ALIASES[low]
    return s.upper().replace(" ", "-")


def _fmt_money(val: float) -> str:
    if abs(val) >= 1000:
        return f"{val:,.2f}"
    if abs(val) >= 1:
        return f"{val:.2f}"
    return f"{val:.4g}"


class InfoClient:
    """Client for fast public read-only APIs with optional proxy and mockable transport."""

    def __init__(
        self,
        *,
        proxy_url: str | None = None,
        news_feeds: dict[str, str] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = TIMEOUT,
        now_fn: Callable[[], float] | None = None,
    ):
        self.proxy_url = proxy_url
        self.news_feeds = dict(DEFAULT_NEWS_FEEDS)
        if news_feeds:
            for k, v in news_feeds.items():
                self.news_feeds[k.strip().lower()] = str(v)
        self._transport = transport
        self.timeout = timeout
        self._now = now_fn or time.monotonic
        # (src, dst) -> (rate, date_str, fetched_monotonic)
        self._fx_cache: dict[tuple[str, str], tuple[float, str, float]] = {}

    def _client(self) -> httpx.AsyncClient:
        headers = {"User-Agent": _UA}
        if self._transport is not None:
            return httpx.AsyncClient(
                transport=self._transport, timeout=self.timeout, headers=headers, follow_redirects=True
            )
        return httpx.AsyncClient(
            proxy=self.proxy_url, timeout=self.timeout, headers=headers, follow_redirects=True
        )

    async def wikipedia(self, topic: str) -> str:
        q = topic.strip()
        if not q:
            return "failed: topic must not be empty"
        try:
            async with self._client() as c:
                title = q.replace(" ", "_")
                r = await c.get(f"{WIKI_SUMMARY_URL}/{quote(title, safe='')}")
                data = r.json() if r.status_code == 200 else None
                if data is None or data.get("type") == "disambiguation" or not data.get("extract"):
                    sr = await c.get(
                        WIKI_SEARCH_URL,
                        params={"action": "opensearch", "search": q, "limit": 3, "format": "json"},
                    )
                    sr.raise_for_status()
                    payload = sr.json()
                    hits = payload[1] if isinstance(payload, list) and len(payload) > 1 else []
                    data = None
                    for hit in hits:
                        hr = await c.get(f"{WIKI_SUMMARY_URL}/{quote(str(hit).replace(' ', '_'), safe='')}")
                        if hr.status_code == 200:
                            cand = hr.json()
                            if cand.get("extract") and cand.get("type") != "disambiguation":
                                data = cand
                                break
                            if data is None and cand.get("extract"):
                                data = cand
                if not data or not data.get("extract"):
                    return f"No Wikipedia summary found for {q!r}."
                title_out = str(data.get("title") or q)
                extract = str(data["extract"]).strip()
                if len(extract) > 800:
                    extract = extract[:797].rsplit(" ", 1)[0] + "..."
                return f"{title_out}: {extract}"
        except httpx.HTTPError as e:
            return f"failed: {type(e).__name__}"

    async def convert_currency(self, amount: float, from_currency: str, to_currency: str) -> str:
        if not math.isfinite(amount):
            return "failed: amount must be finite"
        src = _resolve_currency(from_currency)
        dst = _resolve_currency(to_currency)
        if not src:
            return f"failed: unknown currency {from_currency!r}"
        if not dst:
            return f"failed: unknown currency {to_currency!r}"
        if src == dst:
            return f"{_fmt_money(amount)} {src} = {_fmt_money(amount)} {dst}"

        cached = self._fx_cache.get((src, dst))
        now = self._now()
        if cached is not None and (now - cached[2]) < 900.0:
            rate, date_str, _ = cached
        else:
            try:
                async with self._client() as c:
                    r = await c.get(FX_URL, params={"base": src, "symbols": dst})
                    r.raise_for_status()
                    data = r.json()
            except httpx.HTTPError as e:
                return f"failed: {type(e).__name__}"
            rates = data.get("rates") or {}
            if dst not in rates:
                return f"failed: exchange rate unavailable for {src} to {dst}"
            rate = float(rates[dst])
            date_str = str(data.get("date") or "")
            self._fx_cache[(src, dst)] = (rate, date_str, now)

        converted = amount * rate
        suffix = f" (ECB rate {date_str})" if date_str else ""
        return f"{_fmt_money(amount)} {src} = {_fmt_money(converted)} {dst}{suffix}"

    async def get_market_price(self, symbol: str) -> str:
        raw = symbol.strip()
        if not raw:
            return "failed: symbol must not be empty"
        ticker = _resolve_symbol(raw)
        try:
            async with self._client() as c:
                r = await c.get(
                    f"{YAHOO_CHART_URL}/{quote(ticker, safe='^=-')}",
                    params={"range": "1d", "interval": "1d"},
                )
                r.raise_for_status()
                data = r.json()
        except httpx.HTTPError as e:
            return f"failed: {type(e).__name__}"

        results = (data.get("chart") or {}).get("result") or []
        if not results:
            return f"failed: no quote found for {raw!r}"
        meta = results[0].get("meta") or {}
        price = meta.get("regularMarketPrice")
        if price is None:
            return f"failed: no price available for {ticker}"
        price_f = float(price)
        prev = meta.get("chartPreviousClose") or meta.get("previousClose")
        currency = str(meta.get("currency") or "USD")
        name = str(meta.get("shortName") or meta.get("longName") or ticker)
        sym_out = str(meta.get("symbol") or ticker)

        prefix = "$" if currency == "USD" else ""
        base = f"{name} ({sym_out}): {prefix}{_fmt_money(price_f)} {currency}"
        if prev is not None and float(prev) > 0:
            pct = (price_f - float(prev)) / float(prev) * 100.0
            if abs(pct) < 0.05:
                base += ", flat today"
            else:
                direction = "up" if pct > 0 else "down"
                base += f", {direction} {abs(pct):.2f}% today"
        return base + "."

    async def get_news(self, topic: str = "top", count: int = 5) -> str:
        n = max(1, min(int(count), 8))
        key = re.sub(r"\s+", " ", (topic or "top").strip().lower())
        key = _NEWS_ALIASES.get(key, key)
        url = self.news_feeds.get(key)
        if not url:
            avail = ", ".join(sorted(self.news_feeds))
            return f"failed: unknown news topic {topic!r}; available: {avail}"
        try:
            async with self._client() as c:
                r = await c.get(url)
                r.raise_for_status()
                xml_text = r.text
        except httpx.HTTPError as e:
            return f"failed: {type(e).__name__}"

        try:
            items = _parse_feed_items(xml_text, n)
        except ET.ParseError:
            return "failed: could not parse news feed"
        if not items:
            return f"No headlines available for {key}."

        lines = []
        for idx, (title, desc) in enumerate(items, 1):
            if desc.startswith("Article URL:"):
                desc = ""
            if desc and len(desc) > 140:
                desc = desc[:137].rsplit(" ", 1)[0] + "..."
            lines.append(f"{idx}. {title}" + (f" — {desc}" if desc and desc.lower() != title.lower() else ""))
        return "\n".join(lines)

    async def define_word(self, word: str) -> str:
        w = word.strip()
        if not w:
            return "failed: word must not be empty"
        try:
            async with self._client() as c:
                r = await c.get(f"{DICT_URL}/{quote(w.lower(), safe='')}")
                if r.status_code == 404:
                    return f"No dictionary entry found for {w!r}."
                r.raise_for_status()
                entries = r.json()
        except httpx.HTTPError as e:
            return f"failed: {type(e).__name__}"

        if not isinstance(entries, list) or not entries:
            return f"No dictionary entry found for {w!r}."

        entry = entries[0]
        headword = str(entry.get("word") or w)
        phonetic = str(entry.get("phonetic") or "").strip()
        if not phonetic:
            for ph in entry.get("phonetics") or []:
                if isinstance(ph, dict) and ph.get("text"):
                    phonetic = str(ph["text"]).strip()
                    break

        defs: list[str] = []
        syns: list[str] = []
        for meaning in entry.get("meanings") or []:
            pos = str(meaning.get("partOfSpeech") or "").strip()
            for s in meaning.get("synonyms") or []:
                if isinstance(s, str) and s not in syns and len(syns) < 4:
                    syns.append(s)
            for d in meaning.get("definitions") or []:
                text = str(d.get("definition") or "").strip()
                if text and len(defs) < 3:
                    defs.append(f"({pos}) {text}" if pos else text)
                for s in d.get("synonyms") or []:
                    if isinstance(s, str) and s not in syns and len(syns) < 4:
                        syns.append(s)
                if len(defs) >= 3:
                    break
            if len(defs) >= 3:
                break

        if not defs:
            return f"No definitions found for {w!r}."
        header = f"{headword} {phonetic}:" if phonetic else f"{headword}:"
        out = f"{header} " + " ".join(defs)
        if syns:
            out += f" Synonyms: {', '.join(syns)}."
        return out


def register_builtin_info_tools(
    registry: PluginRegistry,
    cfg: dict[str, Any],
    builtins_cfg: dict[str, Any],
):
    """Register enabled fast public info tools (`wikipedia`, `finance`, `news`, `dictionary`)."""
    proxy = None
    if isinstance(cfg.get("search"), dict):
        proxy = cfg["search"].get("proxy")
    news_cfg = cfg.get("news") if isinstance(cfg.get("news"), dict) else {}
    custom_feeds = news_cfg.get("feeds") if isinstance(news_cfg.get("feeds"), dict) else None

    client = InfoClient(proxy_url=proxy, news_feeds=custom_feeds)

    if builtins_cfg.get("wikipedia", True):
        async def wikipedia(topic: str) -> str:
            """Look up a concise encyclopedia summary on Wikipedia for a person, place, concept, or event.

            Args:
                topic: Subject or article title, e.g. "Eiffel Tower", "Ada Lovelace", "Photosynthesis".
            """
            return await client.wikipedia(topic)

        registry.add_function(wikipedia, trust="read_only", timeout=TIMEOUT + 1.0, source="builtin")
        registry.add_prompt(
            "Use wikipedia for quick encyclopedia facts about people, places, history, and science before falling back to web_search."
        )

    if builtins_cfg.get("finance", True):
        async def convert_currency(amount: float, from_currency: str, to_currency: str) -> str:
            """Convert an amount between world currencies using live exchange rates.

            Args:
                amount: Numeric amount to convert.
                from_currency: Source currency name or ISO code, e.g. "EUR", "dollars", "GBP".
                to_currency: Target currency name or ISO code, e.g. "USD", "yen", "CAD".
            """
            return await client.convert_currency(amount, from_currency, to_currency)

        async def get_market_price(symbol: str) -> str:
            """Get the live price and daily percent change for a stock, ETF, index, commodity, or cryptocurrency.

            Args:
                symbol: Ticker or common name, e.g. "AAPL", "Nvidia", "Bitcoin", "S&P 500", "gold".
            """
            return await client.get_market_price(symbol)

        registry.add_function(convert_currency, trust="read_only", timeout=TIMEOUT + 1.0, source="builtin")
        registry.add_function(get_market_price, trust="read_only", timeout=TIMEOUT + 1.0, source="builtin")
        registry.add_prompt(
            "Use convert_currency for currency exchange rates and get_market_price for stock, index, or crypto prices instead of web_search."
        )

    if builtins_cfg.get("news", True):
        avail = ", ".join(sorted(client.news_feeds))

        async def get_news(topic: str = "top", count: int = 5) -> str:
            """Fetch the latest news headlines for a topic from RSS feeds.

            Args:
                topic: News category such as "top", "world", "tech", "science", "business", or "sports".
                count: Number of headlines from 1 to 8 (default 5).
            """
            return await client.get_news(topic=topic, count=count)

        registry.add_function(get_news, trust="untrusted_input", timeout=TIMEOUT + 1.0, source="builtin")
        registry.add_prompt(
            f"Use get_news for current headlines and news briefings (topics: {avail}) instead of web_search."
        )

    if builtins_cfg.get("dictionary", True):
        async def define_word(word: str) -> str:
            """Look up the dictionary definition, pronunciation, and synonyms of an English word.

            Args:
                word: Single English word to define.
            """
            return await client.define_word(word)

        registry.add_function(define_word, trust="read_only", timeout=TIMEOUT + 1.0, source="builtin")
        registry.add_prompt(
            "Use define_word for word definitions and synonyms."
        )
