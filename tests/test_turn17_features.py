"""1.5.1: /channel lock, texts in the language of the server (welcome, logs, AutoMod), the new ticket panel template."""
from __future__ import annotations

import datetime
import inspect
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import discord  # noqa: E402

from bot.cogs import logging as logs  # noqa: E402
from bot.core import log_texts  # noqa: E402
from bot.core.database import Database  # noqa: E402
from bot.core.utils import change_rules  # noqa: E402
from bot.services import ticket_panels as tp, welcome_text as wt  # noqa: E402

G, NOW = 900000000000000001, datetime.datetime.now(datetime.timezone.utc)
HUNGARIAN = re.compile(r"[áéíóöőúüűÁÉÍÓÖŐÚÜŰ]")


class Channel:
    """Behaves like discord.py: set_permissions replaces the whole rule of the target."""

    def __init__(self, **rules):
        self.id, self.rules = 5, {"everyone": discord.PermissionOverwrite(**rules)} if rules else {}

    def overwrites_for(self, who):
        return discord.PermissionOverwrite.from_pair(*self.rules.get(who, discord.PermissionOverwrite()).pair())

    async def set_permissions(self, who, *, overwrite=None, reason=None):
        self.rules.pop(who, None)
        if overwrite is not None:
            self.rules[who] = overwrite


class TextChannel(Channel, discord.TextChannel):
    __slots__ = ("rules", "id")

    def __init__(self, **rules):
        Channel.__init__(self, **rules)


class Base(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.folder.name) / "t.db")
        await self.db.connect()

    async def asyncTearDown(self):
        await self.db.close()
        self.folder.cleanup()


class Lock(Base):
    async def run_commands(self, **rules):
        from bot.cogs.moderation import ModerationCog
        cog, channel = ModerationCog(SimpleNamespace(db=self.db)), TextChannel(**rules)
        i = SimpleNamespace(channel=channel, user="mod", guild=SimpleNamespace(id=G, default_role="everyone"), response=SimpleNamespace(send_message=AsyncMock()))
        await cog.lock.callback(cog, i, "x")
        locked = channel.overwrites_for("everyone")
        await cog.lock.callback(cog, i, "x")   # locking twice must not forget what it was before
        await cog.unlock.callback(cog, i)
        return locked, channel.overwrites_for("everyone")

    async def test_only_send_messages_changes(self):
        for rules in ({}, {"view_channel": False, "add_reactions": True}, {"view_channel": True, "send_messages": True}):
            locked, after = await self.run_commands(**rules)
            self.assertIs(locked.send_messages, False)
            self.assertEqual(dict(locked), {**dict(discord.PermissionOverwrite(**rules)), "send_messages": False})
            self.assertEqual(dict(after), dict(discord.PermissionOverwrite(**rules)))

    async def test_empty_rule_is_removed(self):
        channel = Channel(send_messages=False)
        await change_rules(channel, "everyone", send_messages=None)
        self.assertEqual(channel.rules, {})


class Texts(unittest.TestCase):
    def test_ready_made_texts_follow_the_language(self):
        for goodbye, texts in ((False, wt.WELCOME), (True, wt.GOODBYE)):
            for text in (*texts.values(), None, "", *(() if goodbye else wt._EARLIER)):
                for lang in texts:
                    self.assertEqual(wt.localized_template(text, lang, goodbye=goodbye), texts[lang])
        self.assertEqual(wt.localized_template("Szia {mention}!", "en"), "Szia {mention}!")

    def test_ticket_template(self):
        guild = SimpleNamespace(get_channel=lambda i: None, get_role=lambda i: None)
        for lang in ("en", "hu", "de", "ja"):
            panel = tp.default_panel(lang)
            self.assertEqual([c["id"] for c in panel["categories"]], ["support", "report", "appeal", "partnership", "other"])
            tp.validate_panel(guild, panel)
            self.assertEqual(bool(HUNGARIAN.search(panel["description"])), lang in ("hu", "de"))
        self.assertEqual(tp.default_panel("xx"), tp.default_panel("en"))

    def test_words_are_complete(self):
        for hu, row in {**log_texts.WORDS, **log_texts.LINES}.items():
            self.assertTrue(len(row) == 3 and all(row), hu)
            for text in row:
                self.assertEqual(sorted(re.findall(r"\{\d\}", text)), sorted(re.findall(r"\{\d\}", hu)), hu)
        self.assertEqual(log_texts.problem("Hiányzó botjogosultság: Csatorna megtekintése, Linkek beágyazása", "en"), "The bot is missing these permissions: View Channel, Embed Links")
        self.assertEqual(log_texts.value(log_texts.mark("Nem"), "hu"), "Nem")
        self.assertEqual(log_texts.value("Nem", "en"), "Nem")   # a member's own word


def thing(tid, name, **more):
    m = MagicMock()
    m.id, m.name, m.mention = tid, name, f"<@{tid}>"
    m.__str__ = lambda s: name
    for key, val in more.items():
        setattr(m, key, val)
    return m


class Logs(Base):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.sent, self.dest = [], thing(900, "log")

        async def send(**kwargs):
            self.sent.append(kwargs["embed"])
        self.dest.send = send
        self.cog = logs.ServerLogsCog(MagicMock(db=self.db))
        self.cog.destination = AsyncMock(return_value=self.dest)
        self.cog._is_duplicate = lambda *a, **k: False
        self.guild = MagicMock(spec=discord.Guild)
        self.guild.id, self.guild.name, self.guild.member_count, self.guild.icon = G, "Home", 5, None
        self.guild.me = SimpleNamespace(id=77)
        self.guild.get_member = lambda i: None

    def user(self, **more):
        base = {"bot": False, "guild": self.guild, "created_at": NOW, "joined_at": NOW, "roles": [], "nick": None, "timed_out_until": None, "display_avatar": None}
        return thing(1, "ann", **{**base, **more})

    async def fire_all(self):
        """One of everything that the log can write."""
        cog, g, user = self.cog, self.guild, self.user()
        r1 = thing(10, "red", guild=g, color="#111111", hoist=True, mentionable=False, permissions=discord.Permissions(1), is_default=lambda: False)
        r2 = thing(10, "blue", guild=g, color="#222222", hoist=False, mentionable=True, permissions=discord.Permissions(2), is_default=lambda: False)
        cat = thing(30, "cat")

        def text(name, **more):
            c = MagicMock(spec=discord.TextChannel)
            base = {"id": 20, "name": name, "mention": "<#20>", "guild": g, "type": "text", "category": None, "category_id": None, "topic": None, "slowmode_delay": 0, "nsfw": False, "overwrites": {}}
            for key, val in {**base, **more}.items():
                setattr(c, key, val)
            return c

        def voice(name, limit, rate):
            c = MagicMock(spec=discord.VoiceChannel)
            for key, val in {"id": 21, "name": name, "mention": "<#21>", "guild": g, "type": "voice", "category": None, "category_id": None, "user_limit": limit, "bitrate": rate, "overwrites": {}}.items():
                setattr(c, key, val)
            return c
        a, b = text("one"), text("two", topic="hi", slowmode_delay=5, nsfw=True, category=cat, category_id=30, overwrites={r1: discord.PermissionOverwrite(send_messages=False)})
        v1, v2 = voice("v1", 0, 64000), voice("v2", 5, 96000)
        state = lambda ch, m=False, d=False: SimpleNamespace(channel=ch, mute=m, deaf=d)  # noqa: E731
        thread = thing(40, "talk", guild=g, parent_id=20, owner=None, owner_id=None)
        g1, g2 = MagicMock(spec=discord.Guild), self.guild
        for s, n in ((g1, 1), (g2, 2)):
            s.name, s.icon, s.banner, s.description = "Home", None, n, None if n == 1 else "text"
            s.verification_level, s.explicit_content_filter, s.vanity_url_code = f"l{n}", f"f{n}", f"v{n}"
        g1.icon, g1.name, g1.id = "x", "Old home", G
        emoji = lambda i, n: thing(i, n)  # noqa: E731
        invite = MagicMock(spec=discord.Invite)
        invite.guild, invite.code, invite.inviter, invite.channel, invite.expires_at, invite.max_uses = g, "abc", None, a, None, 0
        message = MagicMock(guild=g, content="old", author=user, channel=a, id=3)
        after = MagicMock(guild=g, content="", author=user, channel=a, id=3, jump_url="https://discord.com/x")
        steps = [
            cog.on_member_join(user), cog.on_member_remove(user), cog.on_member_remove(self.user(roles=[r1], joined_at=None)), cog.on_member_ban(g, user), cog.on_member_unban(g, user),
            cog.on_member_update(user, self.user(timed_out_until=NOW + datetime.timedelta(hours=1))), cog.on_member_update(self.user(timed_out_until=NOW + datetime.timedelta(hours=1)), user),
            cog.on_member_update(user, self.user(nick="annie")), cog.on_member_update(self.user(roles=[r1]), self.user(roles=[thing(11, "new")])),
            cog.on_message_edit(message, after),
            cog.on_voice_state_update(user, state(v1), state(v1, True, True)), cog.on_voice_state_update(user, state(v1, True, True), state(v1)),
            cog.on_voice_state_update(user, state(None), state(v1)), cog.on_voice_state_update(user, state(v1), state(None)), cog.on_voice_state_update(user, state(v1), state(v2)),
            cog.on_guild_role_create(r1), cog.on_guild_role_delete(r1), cog.on_guild_role_update(r1, r2),
            cog.on_guild_channel_create(a), cog.on_guild_channel_delete(a), cog.on_guild_channel_update(a, b), cog.on_guild_channel_update(b, a), cog.on_guild_channel_update(v1, v2),
            cog.on_thread_create(thread), cog.on_thread_delete(thread), cog.on_guild_update(g1, g2),
            cog._expressions(g, "emoji", [emoji(1, "x"), emoji(2, "y")], [emoji(1, "z"), emoji(3, "w")]), cog._expressions(g, "sticker", [], [emoji(1, "z")]),
            cog.on_invite_create(invite), cog.on_invite_delete(invite),
            cog.send_log(g, title="✅ Log Rendszer Aktiválva", description=f"Log rendszer beállítva.\nBeállította: {user.mention}"),
        ]
        for step in steps:
            count = len(self.sent)
            await step
            self.assertEqual(len(self.sent), count + 1, step)

    async def test_no_hungarian_is_left(self):
        entry = MagicMock(user=None, reason=None)
        labels = set(log_texts.WORDS) - {v for row in log_texts.WORDS.values() for v in row}
        for lang in ("en", "de", "ja"):
            await self.db.update_guild_settings(G, language=lang)
            self.assertEqual(await self.db.get_language(G), lang)
            for found in (None, entry):
                self.sent.clear()
                with patch.object(logs, "_fetch_audit_entry", AsyncMock(return_value=found)):
                    await self.fire_all()
                for e in self.sent:
                    parts = [e.title or "", e.description or "", e.footer.text or "", *(x for f in e.fields for x in (f.name, f.value))]
                    for part in parts:
                        self.assertNotRegex(part, "[\x02\x03]")
                        if lang != "de":
                            self.assertNotRegex(part, HUNGARIAN)
                        for word in re.split(r"[\n:*`]+", part):
                            self.assertNotIn(re.sub(r"^\W+|\W+$", "", word), labels, (lang, part))

    async def test_hungarian_stays_hungarian(self):
        await self.db.update_guild_settings(G, language="hu")
        with patch.object(logs, "_fetch_audit_entry", AsyncMock(return_value=None)):
            await self.cog.on_guild_channel_delete(SimpleNamespace(id=20, name="one", guild=self.guild, type="text"))
        self.assertEqual([(f.name, f.value) for f in self.sent[0].fields][0], ("Csatorna neve", "`one`"))
        self.assertIn(("Törölte", "Ismeretlen"), [(f.name, f.value) for f in self.sent[0].fields])

    async def test_every_listener_is_covered(self):
        source = inspect.getsource(Logs.fire_all) + "on_raw_message_delete on_raw_bulk_message_delete on_guild_emojis_update on_guild_stickers_update"
        for name, _ in self.cog.get_listeners():
            self.assertIn(name, source)


class AutoMod(Base):
    async def test_report_and_notice(self):
        from bot.cogs.automod import AutoModCog
        dest, member = MagicMock(send=AsyncMock()), MagicMock(spec=discord.Member)
        member.id, member.mention, member.send, member.warn = 1, "<@1>", AsyncMock(), None
        guild = MagicMock(id=G)
        guild.name = "Home"
        message = MagicMock(guild=guild, author=member, content="Reklám", delete=AsyncMock())
        message.channel.mention = "<#1>"
        cog = AutoModCog(MagicMock(db=self.db))
        await self.db.update_guild_settings(G, language="en")
        with patch("bot.cogs.logging.log_destination", AsyncMock(return_value=dest)):
            await cog._execute_automod_action(message, "Reklám", {"action": "delete", "notify": 1})
        embed = dest.send.await_args.kwargs["embed"]
        self.assertIn("Advertising", embed.title)
        self.assertEqual(embed.description, "**Member:** <@1> (`1`)\n**Channel:** <#1>\n**Action:** Message deleted\n**Content:** `Reklám`")
        self.assertNotRegex(member.send.await_args.kwargs["embed"].description, HUNGARIAN)


if __name__ == "__main__":
    unittest.main()
