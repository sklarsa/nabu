"""The model's only powers: web_search (own SearXNG) and read_page (pages those searches
returned, fetched through the egress proxy, which refuses non-public addresses)."""
import httpx
import trafilatura

MAX_BYTES = 2 * 1024 * 1024
MAX_CHARS = 4000
PAGES_PER_TURN = 2
TIMEOUT = 5


class Tools:
    def __init__(self, searxng_url: str, proxy_url: str | None, results: int = 5):
        self.searxng_url = searxng_url
        self.proxy_url = proxy_url
        self.results = results
        self.seen: set[str] = set()  # URLs web_search returned this session
        self.pages = 0

    def new_turn(self):
        self.pages = 0

    async def web_search(self, query: str) -> str:
        async with httpx.AsyncClient(timeout=TIMEOUT) as c:
            r = await c.get(f"{self.searxng_url}/search", params={"q": query, "format": "json"})
            r.raise_for_status()
        hits = r.json()["results"][: self.results]
        self.seen.update(h["url"] for h in hits)
        return "\n".join(f"{h['title']} — {h['url']} — {h.get('content', '')}" for h in hits)

    async def read_page(self, url: str) -> str:
        if url not in self.seen:
            return "refused: not from a search result"
        if not url.startswith(("http://", "https://")):
            return "refused: not a web page"
        if self.pages >= PAGES_PER_TURN:
            return "refused: too many pages this turn"
        self.pages += 1
        try:
            async with httpx.AsyncClient(proxy=self.proxy_url, timeout=TIMEOUT,
                                         follow_redirects=True) as c:
                async with c.stream("GET", url) as r:
                    r.raise_for_status()
                    body = bytearray()
                    async for chunk in r.aiter_bytes():
                        body += chunk
                        if len(body) > MAX_BYTES:
                            return "failed: page too large"
        except httpx.HTTPError as e:
            return f"failed: {type(e).__name__}"
        text = trafilatura.extract(body.decode(r.encoding or "utf-8", "replace")) or ""
        return text[:MAX_CHARS] or "failed: no readable text"
