"""In-memory short-term conversation memory and dynamic Breeze-TTS-2 voice style state."""
from __future__ import annotations

from collections.abc import Callable
import time
from typing import Any

from plugins import PluginRegistry


def _extract_text(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str):
                parts.append(item["text"].strip())
        return " ".join(p for p in parts if p)
    return ""


class ConversationMemory:
    """Keeps recent user/assistant text turns in memory across short session gaps (e.g. 3 min),
    enabling follow-ups, 'repeat that', and 'spell that' even after the 6 s idle timeout."""

    def __init__(
        self,
        *,
        ttl_secs: float = 180.0,
        max_turns: int = 6,
        now_fn: Callable[[], float] | None = None,
    ):
        self.ttl_secs = max(0.0, float(ttl_secs))
        self.max_turns = max(1, int(max_turns))
        self._now = now_fn or time.monotonic
        self._messages: list[dict[str, str]] = []
        self._updated_at: float | None = None

    def recent(self) -> list[dict[str, str]]:
        if self.ttl_secs <= 0 or not self._messages or self._updated_at is None:
            return []
        if (self._now() - self._updated_at) > self.ttl_secs:
            self.clear()
            return []
        return [dict(m) for m in self._messages]

    def save_from_messages(self, messages: list[dict[str, Any]]):
        """Extract clean text-only user/assistant turns from an LLMContext message list."""
        cleaned: list[dict[str, str]] = []
        for m in messages:
            if not isinstance(m, dict):
                continue
            role = m.get("role")
            if role not in ("user", "assistant"):
                continue
            text = _extract_text(m.get("content"))
            if not text:
                continue
            cleaned.append({"role": role, "content": text})

        if not cleaned:
            return
        max_msgs = self.max_turns * 2
        trimmed = cleaned[-max_msgs:]
        # Always start history on a user message so LLM chat templates stay valid
        while trimmed and trimmed[0]["role"] != "user":
            trimmed.pop(0)
        if trimmed:
            self._messages = trimmed
            self._updated_at = self._now()

    def clear(self):
        self._messages = []
        self._updated_at = None


class VoiceState:
    """Server-wide mutable TTS style (`instructions`) for Breeze-TTS-2."""

    def __init__(self, default_instructions: str | None = None):
        self.default_instructions = default_instructions
        self.instructions = default_instructions
        self._listeners: set[Callable[[str | None], None]] = set()

    def subscribe(self, fn: Callable[[str | None], None]) -> Callable[[], None]:
        self._listeners.add(fn)
        return lambda: self._listeners.discard(fn)

    def _notify(self):
        for fn in list(self._listeners):
            fn(self.instructions)

    def set_style(self, style: str) -> str:
        clean = style.strip()
        if not clean:
            return "failed: provide a style description or set reset=true"
        self.instructions = clean
        self._notify()
        return f"Voice style updated to: {clean}"

    def reset(self) -> str:
        self.instructions = self.default_instructions
        self._notify()
        return "Voice style reset to default."


def register_builtin_voice_tool(registry: PluginRegistry, voice_state: VoiceState):
    """Register `set_voice_style` for changing Breeze-TTS-2 delivery on the fly."""

    def set_voice_style(style: str = "", reset: bool = False) -> str:
        """Change how Nabu's voice sounds (tone, pace, whisper, accent, persona) or reset to default.

        Args:
            style: Short natural-language voice direction, e.g. "Speak in a soft whisper slowly." or "A calm late-night radio host speaking warmly."
            reset: Set true to return to the default voice style.
        """
        if reset:
            return voice_state.reset()
        return voice_state.set_style(style)

    registry.add_function(set_voice_style, trust="read_only", timeout=2.0, source="builtin")
    registry.add_prompt(
        "Use set_voice_style when asked to change your speaking style, speed, whisper mode, accent, or reset your voice."
    )
