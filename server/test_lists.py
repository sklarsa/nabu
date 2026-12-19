"""Tests for SQLite-backed to-do and named list tools (`server/lists.py`)."""
from pathlib import Path
import tempfile
import unittest

from lists import ListManager, normalize_list_name
from plugins import build_registry


class ListManagerTest(unittest.IsolatedAsyncioTestCase):
    def test_name_normalization(self):
        self.assertEqual(normalize_list_name(""), "todo")
        self.assertEqual(normalize_list_name("to-do list"), "todo")
        self.assertEqual(normalize_list_name("Tasks"), "todo")
        self.assertEqual(normalize_list_name("Grocery List"), "shopping")
        self.assertEqual(normalize_list_name("Packing list"), "packing")

    def test_crud_dedup_fuzzy_match_and_persistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "nabu.db")
            lm = ListManager(db)

            self.assertEqual(lm.read_list(), "Your to-do list is empty.")
            self.assertEqual(lm.manage_list("add", "buy milk"), "Added buy milk to your to-do list.")
            self.assertEqual(lm.manage_list("add", "Buy Milk"), "'buy milk' is already on your to-do list.")
            self.assertEqual(lm.manage_list("add", "call dentist"), "Added call dentist to your to-do list.")
            self.assertEqual(lm.manage_list("add", "eggs", "grocery list"), "Added eggs to your shopping list.")

            self.assertEqual(lm.read_list("to-do"), "To-do list (2 items): buy milk, call dentist.")
            self.assertEqual(lm.read_list("all"), "Lists: shopping list (1), to-do list (2).")

            # Fuzzy match ("milk" -> "buy milk")
            self.assertEqual(lm.manage_list("done", "milk"), "Checked off buy milk from your to-do list.")
            lm.close()

            # Persistence across reopen
            lm2 = ListManager(db)
            self.addCleanup(lm2.close)
            self.assertEqual(lm2.read_list(), "To-do list (1 item): call dentist.")
            self.assertEqual(lm2.manage_list("remove", "dentist"), "Removed call dentist from your to-do list.")
            self.assertEqual(lm2.read_list(), "Your to-do list is empty.")

            # Clear shopping list
            self.assertEqual(lm2.manage_list("clear", list_name="shopping"), "Cleared 1 item from your shopping list.")
            self.assertEqual(lm2.manage_list("clear", list_name="shopping"), "Your shopping list is already empty.")

            # Ambiguous match & missing item
            lm2.manage_list("add", "red apples")
            lm2.manage_list("add", "green apples")
            self.assertIn("Multiple items match", lm2.manage_list("remove", "apples"))
            self.assertIn("Could not find", lm2.manage_list("remove", "bananas"))

    async def test_registry_toggle(self):
        reg = await build_registry({
            "db_path": ":memory:",
            "builtins": {
                "conversions": False, "time": False, "end_session": False,
                "weather": False, "timers": False, "voice_style": False,
                "wikipedia": False, "finance": False, "news": False,
                "dictionary": False, "sports": False, "tides": False,
                "lists": True,
            },
        })
        self.addAsyncCleanup(reg.aclose)
        self.assertEqual([t.name for t in reg.tools], ["manage_list", "read_list"])


if __name__ == "__main__":
    unittest.main()
