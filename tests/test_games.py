"""Casino math, hunt rolls and i18n fallbacks."""

from __future__ import annotations

import os
import sys
import unittest
from itertools import product

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from bot.cogs import casino, hunt
from bot.core.i18n import STRINGS, t


class TestCasino(unittest.TestCase):
    def test_slots_house_edge(self):
        w, total = casino.SLOT_WEIGHTS, sum(casino.SLOT_WEIGHTS.values())
        ev = sum(w[a] * w[b] * w[c] / total ** 3 * casino.slot_multiplier([a, b, c]) for a, b, c in product(w, repeat=3))
        self.assertLess(ev, 1.0)
        self.assertGreater(ev, 0.9)

    def test_roulette(self):
        self.assertEqual(casino.roulette_payout("red", 1), 2)
        self.assertEqual(casino.roulette_payout("piros", 2), 0)
        self.assertEqual(casino.roulette_payout("even", 0), 0)  # zero loses outside bets
        self.assertEqual(casino.roulette_payout("17", 17), 36)
        self.assertIsNone(casino.roulette_payout("banana", 3))
        self.assertIsNone(casino.roulette_payout("37", 3))

    def test_hand_value(self):
        self.assertEqual(casino.hand_value(["A", "K"]), 21)
        self.assertEqual(casino.hand_value(["A", "A", "9"]), 21)
        self.assertEqual(casino.hand_value(["K", "Q", "5"]), 25)

    def test_crash_point(self):
        self.assertTrue(all(casino.crash_point() >= 1.0 for _ in range(500)))


class TestHunt(unittest.TestCase):
    def test_roll(self):
        animals = hunt.roll_animals(200)
        self.assertEqual(len(animals), 200)
        self.assertTrue(all(a in hunt.ANIMAL_RARITY for a in animals))


class TestI18n(unittest.TestCase):
    def test_every_key_has_both_languages(self):
        for key, entry in STRINGS.items():
            self.assertLessEqual({"hu", "en"}, set(entry), key)

    def test_fallback(self):
        self.assertEqual(t("xx", "push"), STRINGS["push"]["en"])
