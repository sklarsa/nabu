"""SQLite-backed countdown timer manager and LLM tools for nabu.

Keeps a single minimal SQLite table (`timers`) so active timers survive server restarts.
When a timer expires, the background scheduler enqueues a repeating ring alert on `AlertHub`.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
import os
from pathlib import Path
import sqlite3
import time
from typing import Any, Literal
import uuid

from loguru import logger

from alerts import Alert, AlertHub
from plugins import PluginRegistry

MAX_TIMERS = 16
MAX_DURATION_SECS = 86_400  # 24 hours
POLL_INTERVAL_SECS = 0.5


def resolve_db_path(configured: str | None = None) -> str:
    """Choose a writable SQLite path: configured path (default `/data/nabu.db`), falling back
    to `/tmp/nabu.db` when running in a read-only container without `/data` mounted."""
    raw = configured or os.environ.get("NABU_DB_PATH") or "/data/nabu.db"
    if raw == ":memory:":
        return raw
    p = Path(raw)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        # Verify parent directory is writable before SQLite tries to open/create journal files
        if os.access(p.parent, os.W_OK):
            return str(p)
    except OSError:
        pass
    fallback = "/tmp/nabu.db"
    logger.info(f"timers: {p.parent} not writable; using {fallback}")
    return fallback


def fmt_duration(seconds: float) -> str:
    """Human-friendly spoken duration, e.g. '10 minutes', '1 hour 5 minutes', '45 seconds'."""
    total = max(0, int(round(seconds)))
    if total == 0:
        return "0 seconds"
    hours, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    parts: list[str] = []
    if hours:
        parts.append(f"{hours} {'hour' if hours == 1 else 'hours'}")
    if mins:
        parts.append(f"{mins} {'minute' if mins == 1 else 'minutes'}")
    if secs and not hours:
        parts.append(f"{secs} {'second' if secs == 1 else 'seconds'}")
    return " ".join(parts)


@dataclass(frozen=True)
class TimerRecord:
    id: str
    label: str
    duration_secs: float
    end_at: float | None
    remaining_secs: float | None
    state: str  # "running" | "paused" | "ringing"
    created_at: float

    def remaining(self, now: float) -> float:
        if self.state == "paused":
            return max(0.0, self.remaining_secs or 0.0)
        if self.state == "ringing":
            return 0.0
        return max(0.0, (self.end_at or now) - now)

    def display_name(self) -> str:
        if self.label:
            return f"{self.label} timer" if not self.label.lower().endswith("timer") else self.label
        return f"{fmt_duration(self.duration_secs)} timer"


class TimerManager:
    """Manages persistent countdown timers and fires expiring timers into `AlertHub`."""

    def __init__(
        self,
        db_path: str | None = None,
        *,
        alert_hub: AlertHub | None = None,
        now_fn: Callable[[], float] | None = None,
        ring_timeout_secs: float = 60.0,
    ):
        self.db_path = resolve_db_path(db_path)
        self.alert_hub = alert_hub
        self._now = now_fn or time.time
        self._ring_timeout_secs = ring_timeout_secs
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS timers (
                id TEXT PRIMARY KEY,
                label TEXT NOT NULL,
                duration_secs REAL NOT NULL,
                end_at REAL,
                remaining_secs REAL,
                state TEXT NOT NULL,
                created_at REAL NOT NULL
            )
            """
        )
        self._conn.execute("DELETE FROM timers WHERE state = 'ringing'")
        self._conn.commit()
        self._task: asyncio.Task | None = None

    def close(self):
        if self._task is not None:
            self._task.cancel()
            self._task = None
        self._conn.close()

    async def aclose(self):
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        self._conn.close()

    def start_scheduler(self):
        if self._task is None:
            self._task = asyncio.create_task(self._run_scheduler())

    async def _run_scheduler(self):
        try:
            while True:
                await self.check_due()
                await asyncio.sleep(POLL_INTERVAL_SECS)
        except asyncio.CancelledError:
            raise

    def _row_to_record(self, row: sqlite3.Row) -> TimerRecord:
        return TimerRecord(
            id=row["id"],
            label=row["label"],
            duration_secs=float(row["duration_secs"]),
            end_at=float(row["end_at"]) if row["end_at"] is not None else None,
            remaining_secs=float(row["remaining_secs"]) if row["remaining_secs"] is not None else None,
            state=row["state"],
            created_at=float(row["created_at"]),
        )

    def list_timers(self) -> list[TimerRecord]:
        rows = self._conn.execute(
            "SELECT * FROM timers ORDER BY created_at ASC"
        ).fetchall()
        return [self._row_to_record(r) for r in rows]

    def _delete(self, timer_id: str):
        self._conn.execute("DELETE FROM timers WHERE id = ?", (timer_id,))
        self._conn.commit()

    def _match(self, label: str, *, prefer_state: str | None = None) -> tuple[TimerRecord | None, str | None]:
        timers = self.list_timers()
        if not timers:
            return None, "No active timers."
        q = label.strip().lower()
        if q:
            exact = [t for t in timers if t.label.lower() == q or t.display_name().lower() == q]
            if len(exact) == 1:
                return exact[0], None
            sub = [t for t in timers if q in t.label.lower() or q in t.display_name().lower()]
            if len(sub) == 1:
                return sub[0], None
            if len(sub) > 1:
                names = ", ".join(t.display_name() for t in sub)
                return None, f"Multiple timers match {label!r}: {names}. Please specify which one."
            return None, f"No timer found matching {label!r}."

        if prefer_state:
            by_state = [t for t in timers if t.state == prefer_state]
            if len(by_state) == 1:
                return by_state[0], None

        if len(timers) == 1:
            return timers[0], None

        names = ", ".join(t.display_name() for t in timers)
        return None, f"Multiple timers are active ({names}). Please specify a label or 'all'."

    def set_timer(self, duration_seconds: int, label: str = "") -> str:
        secs = int(duration_seconds)
        if secs < 1:
            return "failed: duration must be at least 1 second"
        if secs > MAX_DURATION_SECS:
            return "failed: timer duration cannot exceed 24 hours"
        if len(self.list_timers()) >= MAX_TIMERS:
            return f"failed: maximum of {MAX_TIMERS} active timers reached"

        clean_label = label.strip()
        now = self._now()
        tid = uuid.uuid4().hex[:12]
        self._conn.execute(
            "INSERT INTO timers (id, label, duration_secs, end_at, remaining_secs, state, created_at) "
            "VALUES (?, ?, ?, ?, NULL, 'running', ?)",
            (tid, clean_label, float(secs), now + secs, now),
        )
        self._conn.commit()
        name = clean_label if clean_label else "timer"
        if clean_label and not clean_label.lower().endswith("timer"):
            name = f"{clean_label} timer"
        return f"Started {name} for {fmt_duration(secs)}."

    def check_timers(self, label: str = "") -> str:
        now = self._now()
        timers = self.list_timers()
        if not timers:
            return "No active timers."
        if label.strip():
            rec, err = self._match(label)
            if err or rec is None:
                return err or "No matching timer."
            timers = [rec]

        parts: list[str] = []
        for t in timers:
            if t.state == "ringing":
                parts.append(f"{t.display_name()}: ringing now")
            elif t.state == "paused":
                parts.append(f"{t.display_name()}: paused with {fmt_duration(t.remaining(now))} left")
            else:
                parts.append(f"{t.display_name()}: {fmt_duration(t.remaining(now))} left")
        return ". ".join(parts) + "."

    def modify_timer(
        self,
        action: Literal["cancel", "pause", "resume", "add"],
        label: str = "",
        seconds: int = 0,
    ) -> str:
        now = self._now()
        if action == "cancel" and label.strip().lower() == "all":
            timers = self.list_timers()
            if not timers:
                return "No active timers."
            for t in timers:
                if self.alert_hub is not None:
                    self.alert_hub.cancel_by_timer_id(t.id)
                self._delete(t.id)
            return f"Canceled all {len(timers)} timers."

        prefer = {"cancel": "ringing", "pause": "running", "resume": "paused", "add": "running"}.get(action)
        rec, err = self._match(label, prefer_state=prefer)
        if err or rec is None:
            return err or "No matching timer."

        if action == "cancel":
            if self.alert_hub is not None:
                self.alert_hub.cancel_by_timer_id(rec.id)
            self._delete(rec.id)
            return f"Canceled {rec.display_name()}."

        if action == "pause":
            if rec.state != "running":
                return f"{rec.display_name()} is already {rec.state}."
            rem = rec.remaining(now)
            self._conn.execute(
                "UPDATE timers SET state = 'paused', end_at = NULL, remaining_secs = ? WHERE id = ?",
                (rem, rec.id),
            )
            self._conn.commit()
            return f"Paused {rec.display_name()} with {fmt_duration(rem)} left."

        if action == "resume":
            if rec.state != "paused":
                return f"{rec.display_name()} is not paused."
            rem = rec.remaining(now)
            self._conn.execute(
                "UPDATE timers SET state = 'running', end_at = ?, remaining_secs = NULL WHERE id = ?",
                (now + rem, rec.id),
            )
            self._conn.commit()
            return f"Resumed {rec.display_name()} with {fmt_duration(rem)} left."

        if action == "add":
            delta = int(seconds)
            if delta == 0:
                return "failed: seconds must be non-zero for action='add'"
            if rec.state == "ringing":
                return f"{rec.display_name()} is already done."
            new_rem = rec.remaining(now) + delta
            if new_rem <= 0:
                self._delete(rec.id)
                return f"Canceled {rec.display_name()} (remaining time reached zero)."
            if new_rem > MAX_DURATION_SECS:
                return "failed: timer duration cannot exceed 24 hours"
            if rec.state == "paused":
                self._conn.execute(
                    "UPDATE timers SET remaining_secs = ?, duration_secs = duration_secs + ? WHERE id = ?",
                    (new_rem, delta, rec.id),
                )
            else:
                self._conn.execute(
                    "UPDATE timers SET end_at = ?, duration_secs = duration_secs + ? WHERE id = ?",
                    (now + new_rem, delta, rec.id),
                )
            self._conn.commit()
            return f"Updated {rec.display_name()}: {fmt_duration(new_rem)} left."

        return f"failed: unknown action {action!r}"

    async def check_due(self) -> list[TimerRecord]:
        """Fire any running timers whose `end_at <= now` into `AlertHub`."""
        now = self._now()
        rows = self._conn.execute(
            "SELECT * FROM timers WHERE state = 'running' AND end_at <= ? ORDER BY end_at ASC",
            (now,),
        ).fetchall()
        fired: list[TimerRecord] = []
        for row in rows:
            rec = self._row_to_record(row)
            self._conn.execute(
                "UPDATE timers SET state = 'ringing', end_at = NULL, remaining_secs = 0 WHERE id = ?",
                (rec.id,),
            )
            self._conn.commit()
            fired.append(rec)
            spoken = f"Your {rec.display_name()} is done."
            logger.info(f"timer expired: {rec.display_name()} ({rec.id})")
            if self.alert_hub is not None:
                alert = Alert(
                    text=spoken,
                    mode="ring",
                    timer_id=rec.id,
                    ring_timeout_secs=self._ring_timeout_secs,
                    on_done=lambda _aid, _tid=rec.id: self._delete(_tid),
                )
                await self.alert_hub.enqueue(alert)
        return fired


def register_builtin_timer_tools(registry: PluginRegistry, manager: TimerManager):
    """Register `set_timer`, `check_timers`, and `modify_timer` on `registry`."""

    def set_timer(duration_seconds: int, label: str = "") -> str:
        """Start a countdown timer that will chime and announce when finished.

        Args:
            duration_seconds: Total countdown duration in seconds (convert minutes/hours to seconds).
            label: Optional short label, e.g. "pasta", "laundry", or "tea".
        """
        return manager.set_timer(duration_seconds=duration_seconds, label=label)

    def check_timers(label: str = "") -> str:
        """Check remaining time on active or paused timers.

        Args:
            label: Optional timer label to filter by; omit to list all timers.
        """
        return manager.check_timers(label=label)

    def modify_timer(
        action: Literal["cancel", "pause", "resume", "add"],
        label: str = "",
        seconds: int = 0,
    ) -> str:
        """Cancel, pause, resume, or add/subtract time on an active timer.

        Args:
            action: "cancel", "pause", "resume", or "add".
            label: Timer label (or "all" with action="cancel"). Omit if only one timer is active.
            seconds: Seconds to add (negative to subtract) when action="add".
        """
        return manager.modify_timer(action=action, label=label, seconds=seconds)

    registry.add_function(set_timer, trust="read_only", timeout=2.0, source="builtin")
    registry.add_function(check_timers, trust="read_only", timeout=2.0, source="builtin")
    registry.add_function(modify_timer, trust="read_only", timeout=2.0, source="builtin")
    registry.add_prompt(
        "Use set_timer, check_timers, and modify_timer for countdown timers (always convert minutes or hours to seconds)."
    )
