"""1.5.0: the shop, role colours, one server page, 26 website languages, the new footer."""
from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import discord  # noqa: E402

from bot.core.database import Database  # noqa: E402
from bot.core.reply_language import translate  # noqa: E402
from bot.services import role_look, shop  # noqa: E402

G, A, B = 700000000000000001, 800000000000000001, 800000000000000002
STATIC = ROOT / "bot/dashboard/static"


class Role(SimpleNamespace):
    def __ge__(self, other):
        return self.position >= other.position

    def is_default(self):
        return self.position == 0


def role(rid, position, **perms):
    return Role(id=rid, position=position, managed=False, permissions=discord.Permissions(**perms))


class Shop(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.folder.name) / "t.db")
        await self.db.connect()
        roles = {1: role(1, 1), 2: role(2, 2, administrator=True), 3: role(3, 3, ban_members=True), 9: role(9, 9)}
        self.guild = SimpleNamespace(id=G, me=SimpleNamespace(top_role=role(5, 5)), get_role=roles.get)

    async def asyncTearDown(self):
        await self.db.close()
        self.folder.cleanup()

    async def test_only_harmless_roles(self):
        await shop.save(self.db, self.guild, {"name": "ok", "price": 5, "role_id": "1"})
        for rid, text in (("2", "danger"), ("3", "danger"), ("9", "role"), ("77", "role"), ("x", "role")):
            with self.assertRaises(shop.ShopError) as caught:
                await shop.save(self.db, self.guild, {"name": "bad", "price": 5, "role_id": rid})
            self.assertEqual(str(caught.exception), shop.PROBLEMS[text], rid)

    async def test_input(self):
        for body in ({"name": " ", "price": 5}, {"name": "x", "price": 0}, {"name": "x", "price": "abc"}, {"name": "x", "price": 10 ** 12}):
            with self.assertRaises(shop.ShopError):
                await shop.save(self.db, self.guild, body)
        with self.assertRaises(shop.ShopError):
            await shop.save(self.db, self.guild, {"name": "x", "price": 1}, 12345)   # not an item of this server

    async def test_buying(self):
        item = await shop.save(self.db, self.guild, {"name": "Cookie", "price": 10, "stock": 2, "max_each": 1})
        self.assertEqual((await shop.buy(self.db, G, A, item))[0], "poor")
        for uid in (A, B):
            await self.db.add_coins(G, uid, 100)
        self.assertEqual((await shop.buy(self.db, G, A, item))[0], "ok")
        self.assertEqual((await shop.buy(self.db, G, A, item))[0], "limit")
        self.assertEqual((await shop.buy(self.db, G, B, item))[0], "ok")
        self.assertEqual((await shop.buy(self.db, G, B, item))[0], "stock")
        row = (await shop.items(self.db, G))[0]
        self.assertEqual((row["stock"], row["sold"]), (0, 2))
        await shop.save(self.db, self.guild, {"name": "Cookie", "price": 10, "active": False}, item)
        self.assertEqual((await shop.buy(self.db, G, B, item))[0], "missing")
        self.assertEqual((await shop.buy(self.db, G + 1, B, item))[0], "missing")   # another server
        await shop.remove(self.db, G, item)
        self.assertEqual(await shop.items(self.db, G), [])

    def test_answers_are_translated(self):
        for text in [*shop.PROBLEMS.values(), "❌ Ez a termék elfogyott.", "❌ Ebből már nem vehetsz többet."]:
            for lang in ("en", "de", "ja"):
                shown = text if text[0] == "❌" else f"❌ {text}"
                self.assertNotEqual(translate(shown, lang), shown)


class Sources(unittest.TestCase):
    def test_no_undefined_names(self):
        """1.4.0 shipped /rank without an import. pyflakes is optional, so the test is skipped without it."""
        try:
            import pyflakes  # noqa: F401
        except ImportError:
            self.skipTest("pyflakes is not installed")
        found = subprocess.run([sys.executable, "-m", "pyflakes", "bot", "config.py", "main.py"], capture_output=True, text=True, cwd=ROOT).stdout
        self.assertEqual([line for line in found.splitlines() if "undefined name" in line], [])


class Look(unittest.TestCase):
    def make(self, *values):
        c = [discord.Colour(v) if v is not None else None for v in values] + [None] * (3 - len(values))
        return SimpleNamespace(name="r", colour=c[0], secondary_colour=c[1], tertiary_colour=c[2])

    def test_colours(self):
        self.assertEqual(role_look.look(self.make(0))["colors"], [])
        self.assertEqual(role_look.look(self.make(0xFF0000))["colors"], ["#ff0000"])
        self.assertEqual(role_look.look(self.make(0xFF0000, 0x00FF00))["colors"], ["#ff0000", "#00ff00"])
        found = role_look.look(self.make(*role_look.HOLOGRAPHIC))
        self.assertTrue(found["holo"])
        self.assertEqual(found["color"], "#a9c9ff")

    def test_name_uses_the_highest_coloured_role(self):
        member = SimpleNamespace(roles=[self.make(0), self.make(0xFF0000), self.make(0x0000FF, 0x00FFFF), self.make(0)])
        self.assertEqual(role_look.name_colors(member), {"colors": ["#0000ff", "#00ffff"], "holo": False})


class Website(unittest.TestCase):
    def read(self, name):
        return (STATIC / name).read_text("utf-8")

    def test_menu(self):
        page, moved = self.read("index.html"), self.read("manage.js")
        nav = page[page.index("const NAV = ["):page.index("\n];", page.index("const NAV = ["))]
        group = next(line for line in nav.split("\n") if '"Gazdaság és szintek"' in line)
        self.assertEqual(re.findall(r'\["(\w+)", "\w+"', group.split("[[", 1)[1].join(("[", ""))), ["economy", "shop", "levels", "rewards", "leaderboard"])   # the group itself comes first
        for gone in ("languages", "integrations", "general"):
            self.assertNotIn(f'["{gone}"', nav)
            self.assertIn(f"{gone}:", moved.split("const OLD_PAGES")[1].split("\n")[0])

    def test_languages(self):
        script = self.read("i18n.js")
        rows = [json.loads(line.strip().rstrip(",")) for line in script[script.index("const LANGUAGES = ["):script.index("const RTL")].split("\n")[1:-2]]
        self.assertEqual(len(rows), 26)
        self.assertEqual(len({r[3] for r in rows}), 26)   # every language has its own flag
        for code, *_ in rows:
            self.assertTrue(code in ("en", "hu") or (STATIC / f"translations.{code}.js").is_file(), code)

    def test_placeholders_survive_translation(self):
        js = """global.window={};const fs=require("fs"),S=process.argv[1]+"/";const run=f=>new Function("window",fs.readFileSync(S+f,"utf8"))(window);
        run("translations.js");const en=new Map(window.VantiqMessages);for(const f of fs.readdirSync(S))if(/^translations\\.\\w\\w\\.js$/.test(f))run(f);
        const ph=s=>(s.match(/\\{\\w+\\}|`[^`]+`/g)||[]).sort().join();const bad=[];
        for(const c of ["it","pt","nl","pl","ro","uk","ru","tr","ko","zh","id","vi","hi","ar","cs","et","th","ms","tl","bn"])for(const [k,v] of Object.entries(window.VantiqLanguages[c]))if(ph(v)!==ph(en.get(k)??k)||/[\\u2013\\u2014]/.test(v))bad.push(c+": "+k);
        console.log(JSON.stringify(bad))"""
        out = subprocess.run(["node", "-e", js, str(STATIC)], capture_output=True, text=True, check=True).stdout
        self.assertEqual(json.loads(out), [])

    def test_footer(self):
        theme = self.read("theme.js")
        self.assertNotIn("data-lang-select", theme)
        self.assertEqual(theme.count("languageMenu()"), 1)
        from bot.dashboard.look_api import PARTS
        self.assertEqual([PARTS["footer"][f"title_{k}"] for k in ("product", "help", "news", "legal")], [True] * 4)


if __name__ == "__main__":
    unittest.main()
