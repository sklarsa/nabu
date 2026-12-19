"""Unified tool & plugin registry for nabu: built-in web tools, Option A (drop-in Python
plugins), and Option B (external MCP servers over Streamable HTTP)."""
import asyncio
import importlib.util
import inspect
import os
import re
import types
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Union, get_args, get_origin, get_type_hints

from loguru import logger

from mcp_client import MCPClient
from tools import TIMEOUT as WEB_TIMEOUT, Tools

TRUST_LEVELS = ("untrusted_input", "read_only", "sensitive")
DEFAULT_TIMEOUT = 10.0
DEFAULT_MAX_CHARS = 4000


class _BadArgumentsError(Exception):
    """Raised when the LLM supplies invalid arguments for a Python tool."""


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge `override` onto `base` without mutating either dict."""
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def resolve_env_keys(section: dict[str, Any], *, context: str = "") -> dict[str, Any]:
    """Resolve `*_env` entries (e.g. `token_env = "HA_TOKEN"` -> `token = os.environ[...]`)."""
    out = dict(section)
    for k, v in list(out.items()):
        if k.endswith("_env") and len(k) > 4 and isinstance(v, str):
            target = k[:-4]
            if v not in os.environ:
                where = f" in {context}" if context else ""
                raise KeyError(f"missing environment variable {v!r} for {k!r}{where}")
            out[target] = os.environ[v]
        elif isinstance(v, dict):
            out[k] = resolve_env_keys(v, context=f"{context}.{k}" if context else k)
    return out


def _parse_docstring(doc: str | None) -> tuple[str, dict[str, str]]:
    """Extract summary text and Google-style `Args:` parameter descriptions."""
    if not doc:
        return "", {}
    cleaned = inspect.cleandoc(doc)
    lines = cleaned.splitlines()
    summary_lines: list[str] = []
    param_docs: dict[str, str] = {}
    in_args = False
    current_param: str | None = None

    for line in lines:
        stripped = line.strip()
        if re.match(r"^(Args|Arguments|Parameters)\s*:$", stripped):
            in_args = True
            current_param = None
            continue
        if in_args and re.match(r"^(Returns|Raises|Yields|Examples?|Notes?)\s*:$", stripped):
            in_args = False
            current_param = None
            continue
        if not in_args:
            if not param_docs:
                summary_lines.append(line)
        else:
            m = re.match(r"^\s*([a-zA-Z_][a-zA-Z0-9_]*)(?:\s*\([^)]*\))?\s*:\s*(.*)$", line)
            if m:
                current_param = m.group(1)
                param_docs[current_param] = m.group(2).strip()
            elif current_param and stripped:
                param_docs[current_param] = f"{param_docs[current_param]} {stripped}".strip()

    summary = " ".join(part.strip() for part in summary_lines if part.strip())
    return summary, param_docs


def _python_type_to_schema(tp: Any) -> dict[str, Any]:
    if tp is inspect.Parameter.empty or tp is Any:
        return {"type": "string"}
    origin = get_origin(tp)
    args = get_args(tp)

    if origin is Literal:
        vals = list(args)
        if vals and all(isinstance(v, bool) for v in vals):
            return {"type": "boolean", "enum": vals}
        if vals and all(isinstance(v, int) for v in vals):
            return {"type": "integer", "enum": vals}
        if vals and all(isinstance(v, (int, float)) for v in vals):
            return {"type": "number", "enum": vals}
        return {"type": "string", "enum": vals}

    if origin in (Union, types.UnionType):
        non_none = [a for a in args if a is not type(None)]
        if len(non_none) == 1:
            return _python_type_to_schema(non_none[0])
        return {"type": "string"}

    if tp is bool:
        return {"type": "boolean"}
    if tp is int:
        return {"type": "integer"}
    if tp is float:
        return {"type": "number"}
    if tp is str:
        return {"type": "string"}
    if tp is list or origin is list:
        item_schema = _python_type_to_schema(args[0]) if args else {"type": "string"}
        return {"type": "array", "items": item_schema}
    if tp is dict or origin is dict:
        return {"type": "object"}
    return {"type": "string"}


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[[dict[str, Any], "ToolSession"], Awaitable[str]]
    trust: str = "read_only"
    timeout: float = DEFAULT_TIMEOUT
    max_chars: int = DEFAULT_MAX_CHARS
    source: str = "builtin"

    def to_openai_tool(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


class ToolSession:
    """Per-conversation tool execution context (guardrails, per-turn hooks, session data)."""

    def __init__(self, registry: "PluginRegistry", *, log_text: bool = False,
                 on_end: Callable[[], None] | None = None):
        self.registry = registry
        self.log_text = log_text
        self.data: dict[str, Any] = {}
        self.tainted = False
        self.end_requested = False
        self._on_end = on_end
        for hook in registry._session_hooks:
            hook(self)

    def request_end(self):
        """Signal that the conversation should end cleanly after this turn's reply."""
        self.end_requested = True
        if self._on_end is not None:
            self._on_end()

    def new_turn(self):
        self.tainted = False
        for hook in self.registry._turn_hooks:
            hook(self)

    async def call(self, name: str, args: dict[str, Any] | None = None) -> str:
        spec = self.registry.get(name)
        if spec is None:
            return f"failed: unknown tool {name}"
        if spec.trust == "sensitive" and self.tainted:
            logger.warning(f"blocked sensitive tool {name!r}: turn tainted by untrusted input")
            return "refused: sensitive tool blocked after reading untrusted content this turn"
        if spec.trust == "untrusted_input":
            self.tainted = True

        call_args = dict(args or {})
        if self.log_text:
            logger.info(f"tool {name} {call_args!r}")

        try:
            raw = await asyncio.wait_for(spec.handler(call_args, self), timeout=spec.timeout)
        except TimeoutError:
            logger.warning(f"tool {name} timed out after {spec.timeout}s")
            return "failed: timeout"
        except _BadArgumentsError as e:
            logger.warning(f"tool {name} bad arguments: {e}")
            return f"failed: invalid arguments ({e})"
        except Exception as e:
            logger.warning(f"tool {name} failed: {type(e).__name__}: {e}")
            return f"failed: {type(e).__name__}"

        text = "" if raw is None else str(raw)
        if len(text) > spec.max_chars:
            return text[:spec.max_chars]
        return text


def schema_from_function(fn: Callable[..., Any]) -> tuple[str, dict[str, Any], bool]:
    """Derive (description, json_schema_parameters, wants_session) from a Python callable."""
    sig = inspect.signature(fn)
    try:
        hints = get_type_hints(fn)
    except Exception:
        hints = {}
    summary, param_docs = _parse_docstring(fn.__doc__)

    properties: dict[str, Any] = {}
    required: list[str] = []
    wants_session = False

    for pname, param in sig.parameters.items():
        if param.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
            continue
        ann = hints.get(pname, param.annotation)
        if pname == "session" or ann is ToolSession:
            wants_session = True
            continue
        prop = _python_type_to_schema(ann)
        if pname in param_docs:
            prop["description"] = param_docs[pname]
        properties[pname] = prop
        if param.default is inspect.Parameter.empty:
            required.append(pname)

    schema: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    return summary, schema, wants_session


def _wrap_python_function(fn: Callable[..., Any], wants_session: bool):
    sig = inspect.signature(fn)
    is_coro = inspect.iscoroutinefunction(fn)

    async def _handler(args: dict[str, Any], session: ToolSession) -> str:
        kwargs = dict(args)
        if wants_session:
            kwargs["session"] = session
        try:
            bound = sig.bind(**kwargs)
        except TypeError as e:
            raise _BadArgumentsError(str(e)) from e
        bound.apply_defaults()
        if is_coro:
            res = await fn(*bound.args, **bound.kwargs)
        else:
            res = await asyncio.to_thread(fn, *bound.args, **bound.kwargs)
        return "" if res is None else str(res)

    return _handler


class PluginView:
    """Scoped registration interface passed to a Python plugin's `register(plugin, cfg)`."""

    def __init__(self, registry: "PluginRegistry", source: str):
        self._registry = registry
        self._source = source

    def add_tool(self, fn: Callable[..., Any], *, name: str | None = None,
                 description: str | None = None, parameters: dict[str, Any] | None = None,
                 trust: str = "read_only", timeout: float = DEFAULT_TIMEOUT,
                 max_chars: int = DEFAULT_MAX_CHARS):
        self._registry.add_tool(
            fn, name=name, description=description, parameters=parameters,
            trust=trust, timeout=timeout, max_chars=max_chars, source=self._source,
        )

    def add_prompt(self, text: str):
        self._registry.add_prompt(text)

    def add_turn_hook(self, fn: Callable[[ToolSession], None]):
        self._registry.add_turn_hook(fn)

    def add_session_hook(self, fn: Callable[[ToolSession], None]):
        self._registry.add_session_hook(fn)

    def add_shutdown_hook(self, fn: Callable[[], Awaitable[None] | None]):
        self._registry.add_shutdown_hook(fn)


class PluginRegistry:
    """Server-scoped registry combining built-in tools, Python plugins, and MCP servers."""

    def __init__(self):
        self._tools: dict[str, ToolSpec] = {}
        self.prompts: list[str] = []
        self.errors: list[str] = []
        self._turn_hooks: list[Callable[[ToolSession], None]] = []
        self._session_hooks: list[Callable[[ToolSession], None]] = []
        self._shutdown_hooks: list[Callable[[], Awaitable[None] | None]] = []
        self._mcp_clients: list[MCPClient] = []
        self.timer_manager: Any = None
        self.voice_state: Any = None

    @property
    def tools(self) -> list[ToolSpec]:
        return list(self._tools.values())

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def add_raw_tool(self, name: str, description: str, parameters: dict[str, Any],
                     handler: Callable[[dict[str, Any], ToolSession], Awaitable[str]], *,
                     trust: str = "read_only", timeout: float = DEFAULT_TIMEOUT,
                     max_chars: int = DEFAULT_MAX_CHARS, source: str = "builtin"):
        if trust not in TRUST_LEVELS:
            raise ValueError(f"invalid trust level {trust!r}; expected one of {TRUST_LEVELS}")
        if name in self._tools:
            existing = self._tools[name].source
            raise ValueError(f"duplicate tool name {name!r} (already registered by {existing})")
        self._tools[name] = ToolSpec(
            name=name,
            description=description,
            parameters=parameters,
            handler=handler,
            trust=trust,
            timeout=timeout,
            max_chars=max_chars,
            source=source,
        )

    def add_function(self, fn: Callable[..., Any], *, name: str | None = None,
                     description: str | None = None, trust: str = "read_only",
                     timeout: float = DEFAULT_TIMEOUT, max_chars: int = DEFAULT_MAX_CHARS,
                     source: str = "builtin"):
        doc_summary, parameters, wants_session = schema_from_function(fn)
        tool_name = name or fn.__name__
        tool_desc = description if description is not None else doc_summary
        handler = _wrap_python_function(fn, wants_session)
        self.add_raw_tool(
            tool_name, tool_desc, parameters, handler,
            trust=trust, timeout=timeout, max_chars=max_chars, source=source,
        )

    def add_tool(self, fn: Callable[..., Any], *, name: str | None = None,
                 description: str | None = None, parameters: dict[str, Any] | None = None,
                 trust: str = "read_only", timeout: float = DEFAULT_TIMEOUT,
                 max_chars: int = DEFAULT_MAX_CHARS, source: str = "builtin"):
        if parameters is None:
            self.add_function(
                fn, name=name, description=description, trust=trust,
                timeout=timeout, max_chars=max_chars, source=source,
            )
        else:
            tool_name = name or fn.__name__
            tool_desc = description or ""
            self.add_raw_tool(
                tool_name, tool_desc, parameters, fn,
                trust=trust, timeout=timeout, max_chars=max_chars, source=source,
            )

    def add_prompt(self, text: str):
        cleaned = text.strip()
        if cleaned:
            self.prompts.append(cleaned)

    def add_turn_hook(self, fn: Callable[[ToolSession], None]):
        self._turn_hooks.append(fn)

    def add_session_hook(self, fn: Callable[[ToolSession], None]):
        self._session_hooks.append(fn)

    def add_shutdown_hook(self, fn: Callable[[], Awaitable[None] | None]):
        self._shutdown_hooks.append(fn)

    def load_python_plugins(self, plugins_dir: str | Path, plugin_configs: dict[str, Any] | None = None,
                            *, strict: bool = False):
        """Discover and register all `*.py` plugins in `plugins_dir` (Option A)."""
        path = Path(plugins_dir)
        if not path.exists():
            logger.info(f"plugins dir {path} does not exist; skipping Python plugins")
            return
        configs = plugin_configs or {}
        for file in sorted(path.glob("*.py")):
            if file.name.startswith("_"):
                continue
            mod_name = file.stem
            source = f"plugin:{mod_name}"
            try:
                spec = importlib.util.spec_from_file_location(f"nabu_plugin_{mod_name}", file)
                if spec is None or spec.loader is None:
                    raise ImportError(f"cannot load spec for {file}")
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)

                view = PluginView(self, source)
                mod_cfg = configs.get(mod_name, {})
                if not isinstance(mod_cfg, dict):
                    mod_cfg = {}

                if callable(getattr(module, "register", None)):
                    module.register(view, mod_cfg)
                elif hasattr(module, "TOOLS"):
                    for fn in module.TOOLS:
                        view.add_tool(fn)
                    if isinstance(getattr(module, "PROMPT", None), str):
                        view.add_prompt(module.PROMPT)
                else:
                    raise ValueError("plugin must define register(plugin, cfg) or TOOLS")
                logger.info(f"loaded Python plugin {mod_name} from {file}")
            except Exception as e:
                msg = f"{source}: {type(e).__name__}: {e}"
                self.errors.append(msg)
                logger.error(f"failed to load {msg}")
                if strict:
                    raise

    async def load_mcp_servers(self, mcp_configs: list[dict[str, Any]], *, strict: bool = False):
        """Connect to configured MCP Streamable HTTP servers and register their tools (Option B)."""
        for entry in mcp_configs:
            if entry.get("enabled") is False:
                continue
            name = str(entry.get("name") or entry.get("url", "mcp"))
            source = f"mcp:{name}"
            timeout = float(entry.get("timeout", DEFAULT_TIMEOUT))
            max_chars = int(entry.get("max_chars", DEFAULT_MAX_CHARS))
            trust = str(entry.get("trust", "read_only"))
            prefix = str(entry.get("prefix", ""))
            allow = set(entry["allow"]) if "allow" in entry else None
            deny = set(entry.get("deny", ()))
            desc_overrides = entry.get("descriptions") or {}
            trust_overrides = entry.get("tool_trust") or {}

            client = MCPClient(
                entry["url"],
                name=name,
                token=entry.get("token"),
                headers=entry.get("headers"),
                timeout=timeout,
            )
            try:
                remote_tools = await client.list_tools()
                registered = 0
                for tool in remote_tools:
                    if allow is not None and tool.name not in allow:
                        continue
                    if tool.name in deny:
                        continue
                    local_name = f"{prefix}{tool.name}"
                    desc = str(desc_overrides.get(tool.name, tool.description))
                    tool_trust = str(trust_overrides.get(tool.name, trust))

                    async def _call(args: dict[str, Any], _session: ToolSession,
                                    _client=client, _remote=tool.name, _timeout=timeout) -> str:
                        return await _client.call_tool(_remote, args, timeout=_timeout)

                    self.add_raw_tool(
                        local_name, desc, tool.input_schema, _call,
                        trust=tool_trust, timeout=timeout, max_chars=max_chars, source=source,
                    )
                    registered += 1
                self._mcp_clients.append(client)
                if isinstance(entry.get("prompt"), str):
                    self.add_prompt(entry["prompt"])
                logger.info(f"connected MCP server {name} ({registered} tools)")
            except Exception as e:
                await client.aclose()
                msg = f"{source}: {type(e).__name__}: {e}"
                self.errors.append(msg)
                logger.error(f"failed to load {msg}")
                if strict:
                    raise

    def new_session(self, *, log_text: bool = False,
                    on_end: Callable[[], None] | None = None) -> ToolSession:
        return ToolSession(self, log_text=log_text, on_end=on_end)

    def openai_tools(self) -> list[dict[str, Any]]:
        return [spec.to_openai_tool() for spec in self._tools.values()]

    def pipecat_tools(self):
        from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
        from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema

        schemas = [
            FunctionSchema(
                name=spec.name,
                description=spec.description,
                properties=spec.parameters.get("properties", {}),
                required=list(spec.parameters.get("required", [])),
            )
            for spec in self._tools.values()
        ]
        return ToolsSchema(standard_tools=schemas)

    def register_pipecat(self, llm, session: ToolSession):
        from pipecat.services.llm_service import FunctionCallParams

        for spec in self._tools.values():
            async def _dispatch(params: FunctionCallParams, _name=spec.name):
                out = await session.call(_name, dict(params.arguments))
                await params.result_callback(out)

            llm.register_function(spec.name, _dispatch, timeout_secs=spec.timeout + 1.0)

    async def aclose(self):
        for hook in self._shutdown_hooks:
            try:
                res = hook()
                if inspect.isawaitable(res):
                    await res
            except Exception as e:
                logger.warning(f"shutdown hook failed: {type(e).__name__}: {e}")
        for client in self._mcp_clients:
            await client.aclose()
        self._mcp_clients.clear()


def register_builtin_web_tools(registry: PluginRegistry, search_cfg: dict[str, Any]):
    """Register nabu's built-in `web_search` and `read_page` tools."""
    url = search_cfg["url"]
    proxy = search_cfg.get("proxy")
    results = int(search_cfg.get("results", 5))
    key = "_builtin_web_tools"

    def _get_tools(session: ToolSession) -> Tools:
        t = session.data.get(key)
        if t is None:
            t = Tools(url, proxy, results)
            session.data[key] = t
        return t

    async def web_search(query: str, session: ToolSession) -> str:
        """Search the web. Returns title, URL and snippet for the top results.

        Args:
            query: what to search for.
        """
        return await _get_tools(session).web_search(query)

    async def read_page(url: str, session: ToolSession) -> str:
        """Read the main text of a page that web_search returned.

        Args:
            url: a URL from a web_search result.
        """
        return await _get_tools(session).read_page(url)

    registry.add_function(web_search, trust="read_only", timeout=WEB_TIMEOUT + 1.0, source="builtin")
    registry.add_function(read_page, trust="untrusted_input", timeout=WEB_TIMEOUT + 1.0, source="builtin")
    registry.add_turn_hook(lambda session: _get_tools(session).new_turn())


async def build_registry(
    cfg: dict[str, Any],
    *,
    strict: bool = False,
    alert_hub: Any = None,
    voice_state: Any = None,
) -> PluginRegistry:
    """Build a complete PluginRegistry from loaded nabu config."""
    registry = PluginRegistry()

    search_cfg = cfg.get("search")
    if isinstance(search_cfg, dict) and search_cfg.get("enabled", True) and "url" in search_cfg:
        register_builtin_web_tools(registry, search_cfg)

    builtins_cfg = cfg.get("builtins")
    if isinstance(builtins_cfg, dict) and builtins_cfg.get("enabled", True):
        from utility_tools import register_builtin_utility_tools
        register_builtin_utility_tools(registry, cfg, builtins_cfg)
        if builtins_cfg.get("weather", True):
            from weather import register_builtin_weather_tool
            register_builtin_weather_tool(registry, cfg)
        if builtins_cfg.get("timers", True):
            from timers import TimerManager, register_builtin_timer_tools
            tcfg = cfg.get("timers") if isinstance(cfg.get("timers"), dict) else {}
            manager = TimerManager(
                db_path=tcfg.get("db_path") or cfg.get("db_path"),
                alert_hub=alert_hub,
                ring_timeout_secs=float(tcfg.get("ring_timeout_secs", 60.0)),
            )
            register_builtin_timer_tools(registry, manager)
            registry.timer_manager = manager
            registry.add_shutdown_hook(manager.aclose)
        if builtins_cfg.get("voice_style", True):
            from memory import VoiceState, register_builtin_voice_tool
            tts_cfg = cfg.get("tts") if isinstance(cfg.get("tts"), dict) else {}
            vs = voice_state if voice_state is not None else VoiceState(tts_cfg.get("instructions"))
            register_builtin_voice_tool(registry, vs)
            registry.voice_state = vs
        from info_tools import register_builtin_info_tools
        register_builtin_info_tools(registry, cfg, builtins_cfg)
        from sports_tides import register_builtin_sports_and_tides
        register_builtin_sports_and_tides(registry, cfg, builtins_cfg)
        if builtins_cfg.get("lists", True):
            from lists import ListManager, register_builtin_list_tools
            lcfg = cfg.get("lists") if isinstance(cfg.get("lists"), dict) else {}
            lm = ListManager(db_path=lcfg.get("db_path") or cfg.get("db_path"))
            register_builtin_list_tools(registry, lm)
            registry.add_shutdown_hook(lm.close)

    plugins_cfg = cfg.get("plugins")
    if isinstance(plugins_cfg, dict) and plugins_cfg.get("dir"):
        registry.load_python_plugins(plugins_cfg["dir"], plugins_cfg, strict=strict)

    mcp_cfgs = cfg.get("mcp")
    if isinstance(mcp_cfgs, list) and mcp_cfgs:
        await registry.load_mcp_servers(mcp_cfgs, strict=strict)

    if registry.tools:
        names = ", ".join(t.name for t in registry.tools)
        logger.info(f"registered {len(registry.tools)} tools: {names}")
    return registry
