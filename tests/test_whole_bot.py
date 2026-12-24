"""The whole command list, the module switch, /settings and the setup commands; also checks the README and .env.example."""
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord

from bot.core.bot import CommunityBot
from bot.core.command_catalog import CATEGORIES, catalog, walk_public_commands
from bot.core.command_descriptions import DESCRIPTIONS
from bot.core.database import Database
from bot.services import server_settings as ss
from bot.views.setup_views import MODULES, SetupView, load
from config import Config

ROOT = Path(__file__).resolve().parent.parent
GUILD, CHANNEL, ROLE = 1, 10, 20


def reply() -> SimpleNamespace:
    return SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock())


class Whole(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.saved = {k: v for k, v in sys.modules.items() if k.startswith("bot.cogs.")}
        self.bot = CommunityBot()
        self.bot.db = Database(Path(self.tmp.name) / "t.db")
        await self.bot.db.connect()
        for file in sorted((ROOT / "bot/cogs").glob("*.py")):
            if not file.name.startswith("__"):
                await self.bot.load_extension(f"bot.cogs.{file.stem}")
        self.guild = MagicMock(spec=discord.Guild)
        self.guild.id, self.guild.name, self.guild.icon = GUILD, "Test", None
        self.channel = MagicMock(spec=discord.TextChannel)
        self.channel.id, self.channel.mention, self.channel.guild, self.channel.name = CHANNEL, f"<#{CHANNEL}>", self.guild, "general"
        self.channel.permissions_for.return_value = discord.Permissions.all()
        self.channel.send = AsyncMock(return_value=SimpleNamespace(id=99))
        self.guild.get_channel.side_effect = lambda i: self.channel if i == CHANNEL else None
        self.guild.me.guild_permissions = discord.Permissions.all()

    async def asyncTearDown(self):
        for name in list(self.bot.extensions):
            await self.bot.unload_extension(name)
        await self.bot.db.close()
        for name in [k for k in sys.modules if k.startswith("bot.cogs.")]:
            del sys.modules[name]
        sys.modules.update(self.saved)
        self.tmp.cleanup()

    def interaction(self):
        return SimpleNamespace(guild=self.guild, guild_id=GUILD, channel=self.channel, user=SimpleNamespace(id=5), response=reply(), followup=SimpleNamespace(send=AsyncMock()))

    async def test_commands(self):
        roots = [c.name for c in self.bot.tree.get_commands(type=discord.AppCommandType.chat_input)]
        self.assertLessEqual(len(roots) + Config.MAX_CUSTOM_COMMANDS, 100)
        self.assertEqual(sorted(n for _i, _t, names in CATEGORIES for n in names), sorted(set(roots) - {"owner"}))
        names = [c.qualified_name for c in walk_public_commands(self.bot.tree)]
        for name in names:
            self.assertEqual({"en", "hu", "de", "ja", "es", "fr"} - set(DESCRIPTIONS.get(name, {})), set(), name)
            self.assertLessEqual(max(map(len, DESCRIPTIONS[name].values())), 100, name)
        self.assertEqual(sorted(set(DESCRIPTIONS) - set(names) - {"owner", *(n for n in DESCRIPTIONS if n.startswith("owner "))}), [])
        self.assertEqual(len(catalog(self.bot.tree)), len(names))

    async def test_readme_mentions_real_commands(self):
        known = {c.qualified_name for c in walk_public_commands(self.bot.tree)} | {"owner"}
        for name in re.findall(r"`/([a-z0-9 ]+?)(?: [<\[:].*?)?`", (ROOT / "README.md").read_text("utf-8")):
            self.assertTrue(name in known or name.startswith("owner "), name)

    async def test_setup_pages(self):
        states = await load(self.bot, GUILD)
        self.assertEqual(set(states), set(MODULES))
        for module in MODULES.values():
            self.assertTrue((ROOT / f"bot/cogs/{module.cog}.py").exists(), module.cog)
        for key in (None, *MODULES):
            SetupView(5, "en", states, key).to_components()
        with patch.object(Config, "DISABLED_MODULES", frozenset({"tickets"})):
            self.assertNotIn("tickets", await load(self.bot, GUILD))

    async def test_settings(self):
        cog, db = self.bot.get_cog("Beállítások"), self.bot.db
        self.assertEqual([c.value for c in await cog._names(None, "voice xp")], ["voice_xp"])
        for topic in ss.SETTINGS:
            i = self.interaction()
            await cog.show.callback(cog, i, SimpleNamespace(value=topic))
            self.assertIn("/settings change", i.response.send_message.call_args.kwargs["embed"].description)   # nothing was cut off
        for name, text, value in (("voice_xp", "5", 5), ("ticket_hours_enabled", "on", 1), ("raid_action", "Kick", "kick"), ("anti_links", "on", 1), ("antiraid_join_limit", "8", 8),
                                  ("automod_allowed_domains", "https://www.Example.com/a, github.com", '["example.com", "github.com"]'), ("ticket_log_channel_id", f"<#{CHANNEL:018}>", CHANNEL),
                                  ("card_color", "67E0FF", "#67e0ff"), ("goodbye_message", "Bye {username}", "Bye {username}")):
            await cog.change.callback(cog, self.interaction(), name, text)
            self.assertEqual((await ss.load(db, GUILD))[name], value, name)
        before = await ss.load(db, GUILD)
        for name, text in (("voice_xp", "9999"), ("xp_min", "400"), ("raid_action", "explode"), ("card_color", "blue"), ("card_background", "http://x"), ("verify_log_id", "123"), ("nope", "1"), ("guild_id", "7")):
            await cog.change.callback(cog, self.interaction(), name, text)
        self.assertEqual(await ss.load(db, GUILD), before)
        fresh = await ss.load(db, 2)
        for name in ss.ALL:
            await cog.reset.callback(cog, self.interaction(), name)
        self.assertEqual(await ss.load(db, GUILD), fresh)
        listed = (ROOT / "docs/settings.md").read_text("utf-8")
        self.assertEqual([name for name in ss.ALL if f"`{name}`" not in listed], [])

    async def test_honeypot(self):
        cog, i = self.bot.get_cog("Csapda csatorna"), self.interaction()
        await cog.setup_cmd.callback(cog, i, self.channel, "ban")
        data = await self.bot.db.get_honeypot_settings(GUILD)
        self.assertEqual((data["enabled"], data["channel_id"], data["action"], data["warning_message_id"]), (1, CHANNEL, "ban", 99))
        await cog.off_cmd.callback(cog, self.interaction())
        self.assertEqual((await self.bot.db.get_honeypot_settings(GUILD))["enabled"], 0)

    async def test_channel_games(self):
        cog = self.bot.get_cog("Csatorna játékok")
        await cog.counting_cmd.callback(cog, self.interaction(), self.channel, 41)
        data = await self.bot.db.get_counting_settings(GUILD)
        self.assertEqual((data["enabled"], data["channel_id"], data["current"]), (1, CHANNEL, 41))
        self.assertIn("42", self.channel.send.await_args.args[0])
        await cog.wordchain_cmd.callback(cog, self.interaction(), self.channel)
        self.assertEqual((await self.bot.db.get_wordchain_settings(GUILD))["enabled"], 1)
        await cog.off_cmd.callback(cog, self.interaction(), "count")
        self.assertEqual((await self.bot.db.get_counting_settings(GUILD))["enabled"], 0)
        self.channel.permissions_for.return_value = discord.Permissions.none()
        await cog.counting_cmd.callback(cog, self.interaction(), self.channel, None)
        self.assertEqual((await self.bot.db.get_counting_settings(GUILD))["enabled"], 0)

    async def test_level_reward(self):
        role = MagicMock(spec=discord.Role)
        role.id, role.managed, role.permissions = ROLE, False, discord.Permissions.none()
        role.is_default.return_value = False
        role.__lt__ = lambda *_: True
        self.guild.get_role.side_effect = lambda i: role if i == ROLE else None
        cog = self.bot.get_cog("Szintrendszer")
        rows = lambda: self.bot.db.fetch_all("SELECT level, role_id FROM level_rewards")  # noqa: E731
        await cog.reward.callback(cog, self.interaction(), 5, role)
        self.assertEqual(await rows(), [{"level": 5, "role_id": ROLE}])
        role.permissions = discord.Permissions(administrator=True)
        await cog.reward.callback(cog, self.interaction(), 6, role)
        self.assertEqual(len(await rows()), 1)
        await cog.reward.callback(cog, self.interaction(), 5, None)
        self.assertEqual(await rows(), [])

    async def test_shop_item_can_be_removed(self):
        cog = self.bot.get_cog("Gazdaság")
        await self.bot.db.execute("INSERT INTO shop_items (guild_id, name, price) VALUES (?, 'x', 5)", (GUILD,))
        await cog.shop_remove.callback(cog, self.interaction(), 1)
        self.assertEqual(await self.bot.db.fetch_all("SELECT id FROM shop_items"), [])

    async def test_ticket_panel_gets_team_and_category(self):
        role, category = MagicMock(spec=discord.Role), MagicMock(spec=discord.CategoryChannel)
        role.id, category.id = ROLE, 30
        self.guild.get_role.side_effect = lambda i: role if i == ROLE else None
        self.guild.get_channel.side_effect = lambda i: {CHANNEL: self.channel, 30: category}.get(i)
        cog, i = self.bot.get_cog("Tickets"), self.interaction()
        i.user.guild_permissions = discord.Permissions.all()
        await cog.ticket_panel.callback(cog, i, None, None, role, category)
        row = await self.bot.db.fetch_one("SELECT categories, message_id FROM ticket_panels")
        self.assertEqual({(c["staff_role_id"], c["category_id"]) for c in json.loads(row["categories"])}, {(ROLE, 30)})
        self.assertEqual(row["message_id"], 99)


class Clean(unittest.TestCase):
    def test_env_example_lists_every_setting(self):
        used = set(re.findall(r'getenv\("([A-Z_]+)"', (ROOT / "config.py").read_text("utf-8")))
        for file in (ROOT / "bot").rglob("*.py"):
            used |= set(re.findall(r'getenv\("([A-Z_]+)"', file.read_text("utf-8")))
        written = set(re.findall(r"^#? ?([A-Z_]+)=", (ROOT / ".env.example").read_text("utf-8"), re.M))
        self.assertEqual(used, written)
