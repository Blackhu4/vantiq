"""Duplikáció elleni védelem: minden cog egyszer töltődik, minden slash parancs egyszer szerepel,
a persistent role gomb egyszer regisztrálódik, a fallback listener egyszer van bekötve."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from bot.core.bot import CommunityBot  # noqa: E402
from bot.core.database import Database  # noqa: E402
from config import Config  # noqa: E402

COGS_DIR = Path(__file__).resolve().parent.parent / "bot" / "cogs"


class Registration(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        # load/unload_extension swaps the module objects in sys.modules; other test modules hold
        # references to (and patch) the originals, so put those back afterwards.
        self.saved_modules = {k: v for k, v in sys.modules.items() if k.startswith("bot.cogs.")}
        self.patch = patch.object(Config, "DASHBOARD_ENABLED", False)
        self.patch.start()
        self.bot = CommunityBot()
        self.bot.db = Database(Path(self.tmp.name) / "r.db")
        await self.bot.db.connect()
        self.failed: list[str] = []
        for file in sorted(COGS_DIR.glob("*.py")):  # same discovery as CommunityBot.setup_hook
            if file.name.startswith("__"):
                continue
            try:
                await self.bot.load_extension(f"bot.cogs.{file.stem}")
            except Exception as exc:  # noqa: BLE001 - reported by the test below
                self.failed.append(f"{file.stem}: {exc!r}")

    async def asyncTearDown(self) -> None:
        for name in list(self.bot.extensions):
            try:
                await self.bot.unload_extension(name)
            except Exception:  # noqa: BLE001
                pass
        await self.bot.db.close()
        for name in [k for k in sys.modules if k.startswith("bot.cogs.")]:
            del sys.modules[name]
        sys.modules.update(self.saved_modules)
        self.patch.stop()
        self.tmp.cleanup()

    async def test_all_cogs_load(self) -> None:
        self.assertEqual(self.failed, [])

    async def test_new_cogs_load_once(self) -> None:
        self.assertNotIn("bot.cogs.image_editing", [f.split(":")[0] for f in self.failed], self.failed)
        self.assertFalse([f for f in self.failed if f.startswith(("image_editing", "reaction_roles"))], self.failed)
        self.assertIn("Képszerkesztés", self.bot.cogs)
        self.assertIn("Szerepkör Panelek", self.bot.cogs)
        with self.assertRaises(Exception):  # discord.py refuses a second load of the same extension
            await self.bot.load_extension("bot.cogs.image_editing")

    async def test_slash_commands_unique(self) -> None:
        names = Counter(c.name for c in self.bot.tree.get_commands())
        self.assertEqual({n: c for n, c in names.items() if c > 1}, {})
        self.assertEqual(names["caption"], 0)
        self.assertEqual(names["media"], 1)
        self.assertEqual(names["gif"], 1)
        self.assertEqual(names["rolepanel"], 1)
        self.assertEqual(names["search"], 1)  # no second /search group
        rolepanel = self.bot.tree.get_command("rolepanel")
        self.assertEqual(sorted(c.name for c in rolepanel.commands), ["create", "delete", "list", "resend"])
        media = self.bot.tree.get_command("media")
        self.assertEqual(len(media.commands), 25)
        caption = media.get_command("caption")
        params = {p.name: p for p in caption.parameters}
        self.assertEqual(list(params), ["text", "image", "font", "link", "togif"])  # required option first
        self.assertTrue(params["text"].required)
        self.assertEqual(params["image"].type.name, "attachment")
        self.assertIn("futura", [c.value for c in params["font"].choices])
        self.assertTrue(media.get_command("gif").parameters[0].required)
        self.assertTrue(self.bot.tree.get_command("gif").parameters[0].required)

    async def test_role_panel_listeners_and_items_once(self) -> None:
        from bot.views.role_views import RolePanelButton
        await self.bot.register_persistent_views()
        await self.bot.register_persistent_views()
        store = self.bot._connection._view_store
        self.assertEqual(sum(1 for cls in store._dynamic_items.values() if cls is RolePanelButton), 1)
        on_interaction = [l for l in self.bot.extra_events.get("on_interaction", [])
                          if getattr(l, "__qualname__", "").startswith("ReactionRolesCog")]
        self.assertEqual(len(on_interaction), 1)


if __name__ == "__main__":
    unittest.main()
