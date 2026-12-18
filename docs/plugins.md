# Plugins & Private Personalization

`nabu` keeps all personal context, credentials, and private tool integrations outside the public
repository. You can store them in a separate private git repo (recommended) or in gitignored local
files under `server/`.

## 1. Private config overlay

At startup, `server/bot.py` loads `nabu.toml` and deep-merges an optional overlay file on top:

1. `NABU_LOCAL_CONFIG` environment variable, if set; otherwise
2. `nabu.local.toml` next to `nabu.toml` (e.g. `/app/nabu.local.toml`), if present.

Any key ending in `_env` inside `[stt]`, `[llm]`, `[tts]`, `[plugins.*]`, or `[[mcp]]` is resolved
from environment variables (e.g. `token_env = "HA_TOKEN"` sets `token`).

```toml
# nabu.local.toml (kept private, mounted read-only at /app/nabu.local.toml)
timezone = "America/New_York"

[weather]
location = "Boston, MA"  # or set lat = 42.3601, lon = -71.0589, label = "Boston"
units = "fahrenheit"

[llm]
system_append = "Prefer Fahrenheit."
system_append_file = "/app/private/prompt.md"  # optional longer personal context; supports {now}

[plugins]
dir = "/app/plugins"

[plugins.lights]
url = "http://homeassistant.local:8123"
token_env = "HA_TOKEN"

[[mcp]]
name = "calendar"
url = "http://calendar-mcp:8000/mcp"
token_env = "CALENDAR_TOKEN"
prefix = "cal_"
allow = ["list_events", "create_event"]
descriptions = { list_events = "List calendar events for a given date." }
tool_trust = { create_event = "sensitive" }
prompt = "Use cal_list_events when asked about the schedule."
timeout = 5
max_chars = 2000
```

Mount private files via a gitignored `server/compose.override.yml` (or a compose file in a separate
private repo):

```yaml
services:
  nabu:
    volumes:
      - ./nabu.toml:/app/nabu.toml:ro
      - ../nabu-private/nabu.local.toml:/app/nabu.local.toml:ro
      - ../nabu-private/private:/app/private:ro
      - ../nabu-private/plugins:/app/plugins:ro
```

`server/.dockerignore` ensures none of these files are ever copied into a Docker image layer.

---

## 2. Option A: Drop-in Python plugins

Every `*.py` file in `[plugins].dir` (sorted alphabetically; files starting with `_` are ignored) is
loaded once at server startup. Two plugin styles are supported:

### Simple style (`TOOLS` + optional `PROMPT`)

```python
# plugins/timer.py
PROMPT = "Use set_timer when asked to start a countdown."

def set_timer(seconds: int, label: str = "timer") -> str:
    """Start a countdown timer.

    Args:
        seconds: Duration in seconds.
        label: Short label for the timer.
    """
    return f"Started {label} for {seconds} seconds."

TOOLS = [set_timer]
```

Both `async def` and sync `def` functions work (sync functions run in a worker thread). Parameter
JSON schemas and descriptions are derived automatically from type hints and Google-style `Args:`
docstrings.

### Full style (`register(plugin, cfg)`)

Use `register(plugin, cfg)` when you need plugin config from `[plugins.<module_name>]`, trust levels,
per-session state, or lifecycle hooks:

```python
# plugins/lights.py
import httpx

def register(plugin, cfg):
    base_url = cfg["url"]
    headers = {"Authorization": f"Bearer {cfg['token']}"}

    plugin.add_prompt("You can control home lights with set_light.")

    async def set_light(room: str, state: str) -> str:
        """Turn a room's lights on or off.

        Args:
            room: Room name, e.g. kitchen or living room.
            state: Either "on" or "off".
        """
        async with httpx.AsyncClient(timeout=4) as c:
            r = await c.post(f"{base_url}/api/services/light/turn_{state}",
                             headers=headers, json={"area_id": room})
            r.raise_for_status()
        return f"Turned {room} lights {state}."

    plugin.add_tool(set_light, trust="sensitive", timeout=5.0)
```

Accepting a `session` parameter (or annotating `session: ToolSession`) injects the per-conversation
`ToolSession` (excluded from the LLM schema) so a plugin can store per-session data in `session.data`
and reset per-turn counters with `plugin.add_turn_hook(fn)`.

---

## 3. Option B: External MCP servers (Streamable HTTP)

Each `[[mcp]]` table connects to an MCP Streamable HTTP endpoint at startup (supporting both
`application/json` and `text/event-stream` responses, `Mcp-Session-Id`, pagination, and automatic
re-initialization on expired sessions).

Supported `[[mcp]]` fields:

| Field | Default | Description |
|---|---|---|
| `name` | URL | Identifier used in logs and `source` tags |
| `url` | *(required)* | MCP Streamable HTTP endpoint |
| `enabled` | `true` | Set `false` to disable without removing |
| `token` / `token_env` | none | Bearer auth header |
| `headers` | `{}` | Extra HTTP headers (supports `*_env`) |
| `prefix` | `""` | Prefix prepended to exposed tool names |
| `allow` | all | Allowlist of remote tool names (recommended for small local LLMs) |
| `deny` | `[]` | Denylist of remote tool names |
| `descriptions` | `{}` | Per-tool description overrides |
| `trust` | `"read_only"` | Default trust level for tools from this server |
| `tool_trust` | `{}` | Per-tool trust level overrides |
| `timeout` | `10.0` | Per-call timeout in seconds |
| `max_chars` | `4000` | Max characters returned to the LLM |
| `prompt` | none | System prompt snippet appended when connected |

If a Python plugin fails to load or an MCP server is unreachable at startup, `nabu` logs the error,
records it in the registry (`GET /health` reports `errors`), and continues running with the remaining
tools.

---

## 4. Trust levels & guardrails

Every tool has a `trust` level:

- `untrusted_input` — returns untrusted external content (e.g. built-in `read_page`). Calling one
  marks the current turn as **tainted**.
- `read_only` — safe reads (default). Allowed even on a tainted turn.
- `sensitive` — side-effecting or high-privilege actions (e.g. smart-home controls, sending messages,
  creating calendar events). **Blocked** for the remainder of the turn if an `untrusted_input` tool
  has already run on that turn; cleared automatically on the next user turn.

Every tool call also enforces a per-tool timeout (`failed: timeout`) and output clamping
(`max_chars`).

---

## 5. Testing & healthcheck

- `just server-test` runs the unit and integration test suite inside the bot container (including
  sample Python plugins, a live local MCP server, guardrails, and Pipecat wiring).
- `docker compose -f server/compose.yml run --rm nabu python tune.py` evaluates answer length and
  tool use with your active plugins and prompt overlay loaded.
- `GET /health` returns `{"status": "ok", "tools": <count>, "errors": <count>}` without exposing
  private tool names or configuration.
