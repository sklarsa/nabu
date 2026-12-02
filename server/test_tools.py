import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from tools import Tools

ARTICLE = ("<html><body><nav>Home | About | Login</nav><article><h1>Final</h1><p>"
           + "Argentina beat West Germany 3-2 in the 1986 final at the Azteca. " * 20
           + "</p></article><footer>cookie banner</footer></body></html>")


def serve(routes):
    """routes: path -> (content_type, body bytes). Returns base URL."""
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            path = self.path.split("?")[0]
            if path not in routes:
                self.send_error(404)
                return
            ctype, body = routes[path]
            if callable(body):
                body = body(self.path)
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


class ToolsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.pages = {"/article": ("text/html", ARTICLE.encode()),
                      "/big": ("text/html", b"<p>" + b"x" * (3 * 1024 * 1024) + b"</p>"),
                      "/long": ("text/html", ("<article><p>" + "word " * 3000 + "</p></article>").encode())}
        psrv, self.page_url = serve(self.pages)
        self.results = [{"title": f"T{i}", "url": f"{self.page_url}/p{i}", "content": f"snippet {i}"}
                        for i in range(8)]
        self.results[:3] = [
            {"title": "Article", "url": f"{self.page_url}/article", "content": "1986 final"},
            {"title": "Big", "url": f"{self.page_url}/big", "content": "big"},
            {"title": "Long", "url": f"{self.page_url}/long", "content": "long"},
        ]
        self.results.append({"title": "File", "url": "file:///etc/passwd", "content": "x"})
        ssrv, search_url = serve({"/search": ("application/json",
                                              lambda p: json.dumps({"results": self.results}).encode())})
        for s in (psrv, ssrv):
            self.addCleanup(s.server_close)
            self.addCleanup(s.shutdown)
        self.tools = Tools(search_url, proxy_url=None, results=5)

    async def test_web_search_formats_results(self):
        out = await self.tools.web_search("1986 world cup")
        lines = out.splitlines()
        self.assertEqual(len(lines), 5)
        self.assertEqual(lines[0], f"Article — {self.page_url}/article — 1986 final")

    async def test_read_page_rejects_unlisted_url(self):
        await self.tools.web_search("x")
        self.assertEqual(await self.tools.read_page("http://evil.example/?q=secret"),
                         "refused: not from a search result")

    async def test_read_page_rejects_non_http(self):
        self.tools.results = 20
        await self.tools.web_search("x")
        self.assertTrue((await self.tools.read_page("file:///etc/passwd")).startswith("refused"))

    async def test_read_page_extracts_text(self):
        await self.tools.web_search("x")
        out = await self.tools.read_page(f"{self.page_url}/article")
        self.assertIn("Argentina beat West Germany", out)
        self.assertNotIn("<", out)
        self.assertNotIn("Login", out)

    async def test_read_page_truncates_4000(self):
        await self.tools.web_search("x")
        self.assertLessEqual(len(await self.tools.read_page(f"{self.page_url}/long")), 4000)

    async def test_read_page_rejects_over_2mb(self):
        await self.tools.web_search("x")
        self.assertTrue((await self.tools.read_page(f"{self.page_url}/big")).startswith("failed"))

    async def test_read_page_limits_two_per_turn(self):
        await self.tools.web_search("x")
        url = f"{self.page_url}/article"
        await self.tools.read_page(url)
        await self.tools.read_page(url)
        self.assertEqual(await self.tools.read_page(url), "refused: too many pages this turn")
        self.tools.new_turn()
        self.assertIn("Argentina", await self.tools.read_page(url))


if __name__ == "__main__":
    unittest.main()
