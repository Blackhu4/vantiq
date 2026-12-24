"""Command groups, blocklist and leaderboards."""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path


os.environ.setdefault("DISCORD_TOKEN", "test")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot.core.command_catalog import CATEGORIES, category_index

ROOT = Path(__file__).resolve().parent.parent
MEMBER, OTHER = 800000000000000011, 800000000000000012


class Categories(unittest.TestCase):
    def test_every_command_has_one_group(self):
        names = [n for _e, _n, commands in CATEGORIES for n in commands]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(CATEGORIES[category_index("stats counter add")][1][0], "Levels and statistics")
        self.assertEqual(CATEGORIES[category_index("brand new")][1][0], "Utilities")


if __name__ == "__main__":
    unittest.main()
