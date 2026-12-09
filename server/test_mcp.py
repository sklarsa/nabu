"""Tests for the Streamable HTTP MCP client (server/mcp_client.py)."""
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from mcp_client import MCPClient, MCPError


def start_mock_mcp(tools, call_fn, *, require_token=None, sse=False, page_size=None):
    """Run a local Streamable HTTP MCP server for tests. Returns (server, url, state)."""
    state = {"session_id": "sess-1", "inits": 0, "deletes": 0, "calls": [], "expire_next": False}

    class Handler(BaseHTTPRequestHandler):
        def _send_json(self, code, payload, extra_headers=None):
            body = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            for k, v in (extra_headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _send_sse(self, code, events, extra_headers=None):
            chunks = [f"event: message\ndata: {json.dumps(e)}\n\n" for e in events]
            body = "".join(chunks).encode()
            self.send_response(code)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(body)))
            for k, v in (extra_headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_DELETE(self):
            state["deletes"] += 1
            self.send_response(204)
            self.end_headers()

        def do_POST(self):
            if require_token and self.headers.get("Authorization") != f"Bearer {require_token}":
                self.send_error(401)
                return
            length = int(self.headers.get("Content-Length", "0"))
            msg = json.loads(self.rfile.read(length))
            method = msg.get("method")
            req_id = msg.get("id")
            params = msg.get("params") or {}

            if method == "notifications/initialized":
                self.send_response(202)
                self.end_headers()
                return

            if method == "initialize":
                state["inits"] += 1
                state["session_id"] = f"sess-{state['inits']}"
                resp = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "mock-mcp", "version": "1.0"},
                    },
                }
                self._send_json(200, resp, {"Mcp-Session-Id": state["session_id"]})
                return

            if state["expire_next"] and self.headers.get("Mcp-Session-Id") == state["session_id"]:
                state["expire_next"] = False
                self.send_error(404)
                return

            if method == "tools/list":
                start = int(params.get("cursor", "0"))
                if page_size:
                    batch = tools[start:start + page_size]
                    next_cursor = str(start + page_size) if start + page_size < len(tools) else None
                else:
                    batch, next_cursor = tools, None
                result = {"tools": batch}
                if next_cursor is not None:
                    result["nextCursor"] = next_cursor
                resp = {"jsonrpc": "2.0", "id": req_id, "result": result}
            elif method == "tools/call":
                name = params["name"]
                args = params.get("arguments", {})
                state["calls"].append((name, args))
                out = call_fn(name, args)
                if isinstance(out, dict) and "error" in out:
                    resp = {"jsonrpc": "2.0", "id": req_id, "error": out["error"]}
                elif isinstance(out, dict):
                    resp = {"jsonrpc": "2.0", "id": req_id, "result": out}
                else:
                    resp = {"jsonrpc": "2.0", "id": req_id, "result": {
                        "content": [{"type": "text", "text": str(out)}],
                    }}
            else:
                resp = {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": "unknown method"}}

            if sse:
                # Include a server log notification before the matching response.
                self._send_sse(200, [{"jsonrpc": "2.0", "method": "notifications/message", "params": {}}, resp])
            else:
                self._send_json(200, resp)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}/mcp", state


SAMPLE_TOOLS = [
    {
        "name": "list_events",
        "description": "List calendar events for a date.",
        "inputSchema": {
            "type": "object",
            "properties": {"date": {"type": "string", "description": "YYYY-MM-DD"}},
            "required": ["date"],
        },
    },
    {
        "name": "create_event",
        "description": "Create a calendar event.",
        "inputSchema": {
            "type": "object",
            "properties": {"title": {"type": "string"}},
            "required": ["title"],
        },
    },
]


class MCPClientTest(unittest.IsolatedAsyncioTestCase):
    async def test_json_list_call_and_close(self):
        srv, url, state = start_mock_mcp(
            SAMPLE_TOOLS,
            lambda name, args: f"{name}:{args}",
            require_token="secret-tok",
            page_size=1,
        )
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

        client = MCPClient(url, name="cal", token="secret-tok")
        tools = await client.list_tools()
        self.assertEqual([t.name for t in tools], ["list_events", "create_event"])
        self.assertEqual(state["inits"], 1)

        out = await client.call_tool("list_events", {"date": "2026-12-09"})
        self.assertEqual(out, "list_events:{'date': '2026-12-09'}")

        await client.aclose()
        self.assertEqual(state["deletes"], 1)

    async def test_sse_responses_and_is_error(self):
        def handler(name, args):
            if name == "create_event":
                return {"content": [{"type": "text", "text": "calendar full"}], "isError": True}
            return {"content": [{"type": "text", "text": "3pm Dentist"}]}

        srv, url, _ = start_mock_mcp(SAMPLE_TOOLS, handler, sse=True)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

        client = MCPClient(url, name="cal")
        self.addAsyncCleanup(client.aclose)

        self.assertEqual(await client.call_tool("list_events", {"date": "2026-12-09"}), "3pm Dentist")
        self.assertEqual(await client.call_tool("create_event", {"title": "x"}), "error: calendar full")

    async def test_expired_session_404_reinitializes_once(self):
        srv, url, state = start_mock_mcp(SAMPLE_TOOLS, lambda name, args: "ok")
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

        client = MCPClient(url, name="cal")
        self.addAsyncCleanup(client.aclose)

        await client.list_tools()
        self.assertEqual(state["inits"], 1)

        state["expire_next"] = True
        self.assertEqual(await client.call_tool("list_events", {"date": "2026-12-09"}), "ok")
        self.assertEqual(state["inits"], 2)

    async def test_auth_failure_and_rpc_error_raise(self):
        srv, url, _ = start_mock_mcp(
            SAMPLE_TOOLS,
            lambda name, args: {"error": {"code": -32000, "message": "boom"}},
            require_token="right",
        )
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

        bad = MCPClient(url, name="cal", token="wrong")
        self.addAsyncCleanup(bad.aclose)
        with self.assertRaises(MCPError):
            await bad.list_tools()

        good = MCPClient(url, name="cal", token="right")
        self.addAsyncCleanup(good.aclose)
        with self.assertRaises(MCPError) as ctx:
            await good.call_tool("list_events", {"date": "2026-12-09"})
        self.assertIn("boom", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
