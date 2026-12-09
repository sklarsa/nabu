"""Minimal MCP (Model Context Protocol) Streamable HTTP client built on httpx.

Implements the client side of MCP Streamable HTTP (JSON-RPC 2.0 over HTTP POST, supporting
both application/json and text/event-stream responses, session IDs, pagination, and automatic
re-initialization on expired sessions). Zero extra dependencies beyond httpx."""
import asyncio
import json
from dataclasses import dataclass
from typing import Any

import httpx

PROTOCOL_VERSION = "2025-03-26"


class MCPError(Exception):
    """Protocol or server error from an MCP endpoint."""


@dataclass(frozen=True)
class MCPTool:
    name: str
    description: str
    input_schema: dict[str, Any]


def _parse_sse(text: str, req_id: int) -> dict[str, Any]:
    """Extract the JSON-RPC response matching `req_id` from an SSE body."""
    data_lines: list[str] = []

    def flush() -> dict[str, Any] | None:
        if not data_lines:
            return None
        payload = "\n".join(data_lines)
        data_lines.clear()
        try:
            msg = json.loads(payload)
        except json.JSONDecodeError:
            return None
        if isinstance(msg, dict) and msg.get("id") == req_id:
            return msg
        return None

    for raw_line in text.splitlines():
        line = raw_line.rstrip("\r")
        if not line:
            if (found := flush()) is not None:
                return found
        elif line.startswith("data:"):
            data_lines.append(line[5:].lstrip(" "))
    if (found := flush()) is not None:
        return found
    raise MCPError(f"SSE stream ended without response for id {req_id}")


def _format_tool_result(result: dict[str, Any]) -> str:
    """Convert an MCP tools/call result object into plain text for the LLM."""
    parts: list[str] = []
    for block in result.get("content", []):
        if not isinstance(block, dict):
            continue
        btype = block.get("type")
        if btype == "text" and isinstance(block.get("text"), str):
            parts.append(block["text"])
        elif btype == "resource":
            res = block.get("resource") or {}
            if isinstance(res.get("text"), str):
                parts.append(res["text"])
    text = "\n".join(p for p in parts if p).strip()
    if not text and "structuredContent" in result:
        text = json.dumps(result["structuredContent"], separators=(",", ":"))
    if result.get("isError"):
        return f"error: {text}" if text else "error: tool call failed"
    return text or "(empty response)"


class MCPClient:
    """Async MCP Streamable HTTP client for a single remote MCP server."""

    def __init__(self, url: str, *, name: str = "mcp", token: str | None = None,
                 headers: dict[str, str] | None = None, timeout: float = 10.0,
                 client: httpx.AsyncClient | None = None):
        self.url = url
        self.name = name
        self.timeout = timeout
        self._base_headers: dict[str, str] = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": PROTOCOL_VERSION,
        }
        if headers:
            self._base_headers.update(headers)
        if token:
            self._base_headers["Authorization"] = f"Bearer {token}"
        self._client = client or httpx.AsyncClient(timeout=timeout)
        self._owns_client = client is None
        self._session_id: str | None = None
        self._next_id = 0
        self._initialized = False
        self._init_lock = asyncio.Lock()

    def _headers(self) -> dict[str, str]:
        h = dict(self._base_headers)
        if self._session_id:
            h["Mcp-Session-Id"] = self._session_id
        return h

    def _next_req_id(self) -> int:
        self._next_id += 1
        return self._next_id

    async def _post(self, payload: dict[str, Any], *, timeout: float | None = None) -> httpx.Response:
        r = await self._client.post(
            self.url,
            headers=self._headers(),
            content=json.dumps(payload),
            timeout=timeout or self.timeout,
        )
        sid = r.headers.get("mcp-session-id")
        if sid:
            self._session_id = sid
        return r

    async def _rpc(self, method: str, params: dict[str, Any] | None = None, *,
                   timeout: float | None = None) -> dict[str, Any]:
        req_id = self._next_req_id()
        body: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            body["params"] = params
        r = await self._post(body, timeout=timeout)
        if r.status_code == 404 and self._session_id and method != "initialize":
            # Per MCP Streamable HTTP spec, 404 on an existing session means re-initialize.
            self._session_id = None
            self._initialized = False
            await self.initialize()
            r = await self._post(body, timeout=timeout)
        if r.status_code >= 400:
            raise MCPError(f"HTTP {r.status_code} from {self.name}")
        ctype = (r.headers.get("content-type") or "").lower()
        if "text/event-stream" in ctype:
            msg = _parse_sse(r.text, req_id)
        else:
            try:
                msg = r.json()
            except ValueError as e:
                raise MCPError(f"invalid JSON from {self.name}: {e}") from e
        if "error" in msg:
            err = msg["error"]
            detail = err.get("message", str(err)) if isinstance(err, dict) else str(err)
            raise MCPError(f"{self.name} error: {detail}")
        return msg.get("result", {})

    async def initialize(self) -> dict[str, Any]:
        async with self._init_lock:
            if self._initialized:
                return {}
            result = await self._rpc("initialize", {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "nabu", "version": "0.1.0"},
            })
            # Send initialized notification (best-effort; 200/202/204 all valid).
            await self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
            self._initialized = True
            return result

    async def list_tools(self) -> list[MCPTool]:
        if not self._initialized:
            await self.initialize()
        tools: list[MCPTool] = []
        cursor: str | None = None
        for _ in range(20):  # guard against broken infinite pagination
            params = {"cursor": cursor} if cursor else {}
            res = await self._rpc("tools/list", params)
            for item in res.get("tools", []):
                if not isinstance(item, dict) or "name" not in item:
                    continue
                schema = item.get("inputSchema")
                if not isinstance(schema, dict):
                    schema = {"type": "object", "properties": {}}
                tools.append(MCPTool(
                    name=str(item["name"]),
                    description=str(item.get("description") or ""),
                    input_schema=schema,
                ))
            cursor = res.get("nextCursor")
            if not cursor:
                break
        return tools

    async def call_tool(self, name: str, arguments: dict[str, Any], *,
                        timeout: float | None = None) -> str:
        if not self._initialized:
            await self.initialize()
        res = await self._rpc("tools/call", {"name": name, "arguments": arguments}, timeout=timeout)
        return _format_tool_result(res)

    async def aclose(self):
        if self._session_id:
            try:
                await self._client.delete(self.url, headers=self._headers(), timeout=2.0)
            except Exception:
                pass
            self._session_id = None
            self._initialized = False
        if self._owns_client:
            await self._client.aclose()
