"""Minimal SQLite-backed to-do / named list manager and voice tools for nabu.

Shares `/data/nabu.db` (with automatic `/tmp/nabu.db` fallback in read-only containers).
"""
from __future__ import annotations

import re
import sqlite3
import time
from typing import Literal

from plugins import PluginRegistry
from timers import resolve_db_path

MAX_ITEMS_PER_LIST = 100

_LIST_ALIASES: dict[str, str] = {
    "": "todo",
    "to-do": "todo",
    "to do": "todo",
    "todo": "todo",
    "task": "todo",
    "tasks": "todo",
    "grocery": "shopping",
    "groceries": "shopping",
    "shopping": "shopping",
}


def normalize_list_name(raw: str) -> str:
    s = re.sub(r"\s+", " ", (raw or "").strip().lower())
    s = re.sub(r"\s+list$", "", s).strip()
    return _LIST_ALIASES.get(s, s or "todo")


def _display_list(name: str) -> str:
    if name == "todo":
        return "to-do list"
    return f"{name} list"


class ListManager:
    """Stores open to-do / named list items in one minimal SQLite table (`list_items`)."""

    def __init__(self, db_path: str | None = None):
        self.db_path = resolve_db_path(db_path)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS list_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                list_name TEXT NOT NULL,
                item TEXT NOT NULL,
                created_at REAL NOT NULL
            )
            """
        )
        self._conn.commit()

    def close(self):
        self._conn.close()

    def _get_items(self, list_name: str) -> list[tuple[int, str]]:
        rows = self._conn.execute(
            "SELECT id, item FROM list_items WHERE list_name = ? ORDER BY id ASC",
            (list_name,),
        ).fetchall()
        return [(int(r["id"]), str(r["item"])) for r in rows]

    def _find_match(self, list_name: str, query: str) -> tuple[tuple[int, str] | None, str | None]:
        items = self._get_items(list_name)
        if not items:
            return None, f"Your {_display_list(list_name)} is empty."
        q = re.sub(r"\s+", " ", query.strip().lower())
        if not q:
            return None, "failed: specify which item to remove"

        # 1. Exact case-insensitive match
        exact = [it for it in items if it[1].lower() == q]
        if len(exact) == 1:
            return exact[0], None
        # 2. Substring match (either direction, e.g. "milk" <-> "buy milk")
        sub = [it for it in items if q in it[1].lower() or it[1].lower() in q]
        if len(sub) == 1:
            return sub[0], None
        if len(sub) > 1:
            names = ", ".join(it[1] for it in sub[:5])
            return None, f"Multiple items match {query!r}: {names}. Please be more specific."
        return None, f"Could not find {query!r} on your {_display_list(list_name)}."

    def read_list(self, list_name: str = "todo") -> str:
        raw = (list_name or "").strip().lower()
        if raw == "all":
            rows = self._conn.execute(
                "SELECT list_name, COUNT(*) AS n FROM list_items GROUP BY list_name ORDER BY list_name ASC"
            ).fetchall()
            if not rows:
                return "All lists are empty."
            parts = [f"{_display_list(r['list_name'])} ({r['n']})" for r in rows]
            return "Lists: " + ", ".join(parts) + "."

        norm = normalize_list_name(list_name)
        items = self._get_items(norm)
        if not items:
            return f"Your {_display_list(norm)} is empty."
        label = _display_list(norm)
        noun = "item" if len(items) == 1 else "items"
        return f"{label.capitalize()} ({len(items)} {noun}): " + ", ".join(it[1] for it in items) + "."

    def manage_list(
        self,
        action: Literal["add", "remove", "done", "clear"],
        item: str = "",
        list_name: str = "todo",
    ) -> str:
        norm = normalize_list_name(list_name)
        label = _display_list(norm)

        if action == "clear":
            cur = self._conn.execute("DELETE FROM list_items WHERE list_name = ?", (norm,))
            self._conn.commit()
            if cur.rowcount == 0:
                return f"Your {label} is already empty."
            return f"Cleared {cur.rowcount} {'item' if cur.rowcount == 1 else 'items'} from your {label}."

        if action == "add":
            clean = re.sub(r"\s+", " ", item.strip())
            if not clean:
                return "failed: item must not be empty"
            existing = self._get_items(norm)
            if len(existing) >= MAX_ITEMS_PER_LIST:
                return f"failed: {label} is full ({MAX_ITEMS_PER_LIST} items max)"
            for _, text in existing:
                if text.lower() == clean.lower():
                    return f"{text!r} is already on your {label}."
            self._conn.execute(
                "INSERT INTO list_items (list_name, item, created_at) VALUES (?, ?, ?)",
                (norm, clean, time.time()),
            )
            self._conn.commit()
            return f"Added {clean} to your {label}."

        if action in ("remove", "done"):
            match, err = self._find_match(norm, item)
            if err or match is None:
                return err or f"Could not find {item!r}."
            item_id, text = match
            self._conn.execute("DELETE FROM list_items WHERE id = ?", (item_id,))
            self._conn.commit()
            verb = "Checked off" if action == "done" else "Removed"
            return f"{verb} {text} from your {label}."

        return f"failed: unknown action {action!r}; use add, remove, done, or clear"


def register_builtin_list_tools(registry: PluginRegistry, manager: ListManager):
    """Register `manage_list` and `read_list` on `registry`."""

    def manage_list(
        action: Literal["add", "remove", "done", "clear"],
        item: str = "",
        list_name: str = "todo",
    ) -> str:
        """Add, check off, remove, or clear items on the to-do list (or another named list like shopping).

        Args:
            action: "add", "done" (check off), "remove", or "clear".
            item: Item text to add, check off, or remove (not needed for "clear").
            list_name: List name, e.g. "todo" (default) or "shopping".
        """
        return manager.manage_list(action=action, item=item, list_name=list_name)

    def read_list(list_name: str = "todo") -> str:
        """Read all items on the to-do list (or another named list, or "all" to list all non-empty lists).

        Args:
            list_name: List name such as "todo" (default), "shopping", or "all".
        """
        return manager.read_list(list_name=list_name)

    registry.add_function(manage_list, trust="read_only", timeout=2.0, source="builtin")
    registry.add_function(read_list, trust="read_only", timeout=2.0, source="builtin")
    registry.add_prompt(
        "Use manage_list and read_list for to-do lists, tasks, and shopping lists."
    )
