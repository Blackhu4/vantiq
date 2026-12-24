"""1.3.0: daily question, guessing, name days, invites, giveaways, message formats, channel languages, tools."""
from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord
from PIL import Image

os.environ.setdefault("DISCORD_TOKEN", "test")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot.cogs import fun, giveaways as gcog, invites as inv, lookup, minecraft, namedays as ncog, question as qcog, texttools as tt, websites
from bot.cogs.audio_effects import convert
from bot.core import features as ft
from bot.core.database import Database
from bot.music import effects
from bot.services import cards, downloads, extras, giveaways as gw, guess, namedays as nd, question as qs, webdata
from bot.views import setup_views as sv

GID, CHAN, NEWS = 100, 200, 201
HOST, A, B, C = 1, 11, 12, 13


class Base(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "t.db")
        await self.db.connect()
        self.bot = SimpleNamespace(db=self.db, session=None, loop=asyncio.get_running_loop(), user=SimpleNamespace(id=999, display_name="Vantiq", display_avatar=SimpleNamespace(url="https://x/y.png")), get_cog=lambda _n: None)
        self.bot.features = ft.FeatureStates(self.bot)
        self.guild = self.make_guild()
        self.bot.get_guild = lambda gid: self.guild if gid == GID else None

    async def asyncTearDown(self):
        await self.db.close()
        self.tmp.cleanup()

    def make_guild(self):
        guild = MagicMock(spec=discord.Guild)
        guild.id, guild.name, guild.unavailable, guild.owner_id, guild.icon, guild.features, guild.filesize_limit, guild.member_count = GID, "Teszt", False, HOST, None, [], 10_000_000, 5
        self.roles, now = {}, discord.utils.utcnow()
        for i, name in ((50, "VIP"), (51, "Bonus")):
            role = MagicMock(spec=discord.Role)
            role.id, role.name, role.mention = i, name, f"<@&{i}>"
            role.is_default.return_value = False
            self.roles[i] = role
        self.members = {}
        for uid in (HOST, A, B, C):
            m = MagicMock(spec=discord.Member)
            m.id, m.name, m.display_name, m.mention, m.bot, m.guild, m.roles, m.display_avatar = uid, f"m{uid}", f"M{uid}", f"<@{uid}>", False, guild, [], None
            m.created_at, m.joined_at = now - timedelta(days=100), now - timedelta(days=50)
            m.guild_permissions = discord.Permissions(manage_guild=uid == HOST)
            self.members[uid] = m
        self.channels, self.sent = {}, []
        for cid in (CHAN, NEWS):
            ch = MagicMock(spec=discord.TextChannel)
            ch.id, ch.name, ch.mention, ch.guild = cid, f"c{cid}", f"<#{cid}>", guild
            ch.permissions_for.return_value = discord.Permissions.all()

            async def send(*args, _cid=cid, **kwargs):
                self.sent.append((_cid, args, kwargs))
                return SimpleNamespace(id=5000 + len(self.sent), create_thread=AsyncMock())
            ch.send = AsyncMock(side_effect=send)
            partial = MagicMock(edit=AsyncMock(), delete=AsyncMock())
            ch.get_partial_message.return_value = partial
            self.channels[cid] = ch
        guild.get_channel.side_effect = self.channels.get
        guild.get_role.side_effect = self.roles.get
        guild.get_member.side_effect = self.members.get
        guild.me = MagicMock(guild_permissions=discord.Permissions.all())
        return guild

    def interaction(self, uid=A, channel=CHAN):
        i = MagicMock()
        i.client, i.guild, i.guild_id, i.channel_id, i.channel, i.user = self.bot, self.guild, GID, channel, self.channels[channel], self.members[uid]
        i.response.send_message, i.response.defer, i.response.edit_message, i.response.send_modal, i.followup.send = (AsyncMock() for _ in range(5))
        i.response.is_done = lambda: i.response.defer.await_count > 0 or i.response.send_message.await_count > 0
        i.permissions = self.members[uid].guild_permissions
        return i

    @staticmethod
    def said(i) -> str:
        """Everything that was answered, as one text."""
        out = []
        for call in [*i.response.send_message.await_args_list, *i.followup.send.await_args_list]:
            out += [str(a) for a in call.args] + [str(call.kwargs.get("content") or "")]
            card = call.kwargs.get("embed")
            if card:
                out.append(json.dumps(card.to_dict(), ensure_ascii=False))
        return "\n".join(out)


class Giveaways(Base):
    async def start(self, **options):
        return await gw.create(self.bot, self.guild, HOST, "Nitro", 3600, 2, CHAN, options)

    async def test_requirements_entries_and_draw(self):
        ga = await self.start(role_id="50", min_level=3, min_account_days=30, bonus_role_id=51, bonus_entries=5)
        mid = ga["message_id"]
        answer, changed = await gw.toggle(self.bot, self.members[A], mid, "hu")
        self.assertIsNone(changed)
        self.assertIn("<@&50>", answer)
        self.assertIn("3. szint", answer)
        await self.db.execute("INSERT INTO levels (guild_id, user_id, xp, level, last_message_ts) VALUES (?, ?, 0, 5, 0)", (GID, A))
        self.members[A].roles = [self.roles[50], self.roles[51]]
        answer, changed = await gw.toggle(self.bot, self.members[A], mid, "en")
        self.assertIn("**5** entries", answer)
        self.assertEqual(gw.entries(changed), [A])
        self.assertIn("own giveaway", (await gw.toggle(self.bot, self.members[HOST], mid, "en"))[0])
        ga = await gw.get(self.db, GID, mid)
        self.assertEqual(await gw.finish(self.bot, self.guild, ga), [A])
        self.members[A].send.assert_awaited()
        self.assertIn("ended", (await gw.toggle(self.bot, self.members[A], mid, "en"))[0])
        # somebody who lost the role before a new draw can't win, and an earlier winner isn't drawn again
        self.assertEqual(await gw.reroll(self.bot, self.guild, await gw.get(self.db, GID, mid), 1), [])

    async def test_presses_at_the_same_moment(self):
        ga = await self.start()
        await asyncio.gather(*(gw.toggle(self.bot, self.members[u], ga["message_id"], "en") for u in (A, B, C)))
        ga = await gw.get(self.db, GID, ga["message_id"])
        self.assertEqual(sorted(gw.entries(ga)), [A, B, C])
        won = await gw.finish(self.bot, self.guild, ga)
        self.assertEqual(len(set(won)), 2)
        third = await gw.reroll(self.bot, self.guild, await gw.get(self.db, GID, ga["message_id"]), 5)
        self.assertEqual({*won, *third}, {A, B, C})

    async def test_pause_edit_limits(self):
        ga = await self.start()
        ga = await gw.pause(self.bot, self.guild, ga)
        self.assertGreater(ga["end_time"], time.time() + 86400 * 365)
        self.assertIn("paused", (await gw.toggle(self.bot, self.members[A], ga["message_id"], "en"))[0])
        ga = await gw.pause(self.bot, self.guild, await gw.get(self.db, GID, ga["message_id"]))
        self.assertAlmostEqual(ga["end_time"], time.time() + 3600, delta=5)
        ga = await gw.edit(self.bot, self.guild, ga, {"prize": "Új díj", "seconds": 60, "min_level": 2})
        self.assertEqual((ga["prize"], gw.options(ga)["min_level"]), ("Új díj", 2))
        for bad in (dict(seconds=5), dict(prize=""), dict(channel=1), dict(options={"image": "javascript:x"})):
            with self.assertRaises(gw.GiveawayError):
                await gw.create(self.bot, self.guild, HOST, bad.get("prize", "X"), bad.get("seconds", 60), 1, bad.get("channel", CHAN), bad.get("options", {}))

    async def test_old_rows_and_commands(self):
        await self.db.execute("INSERT INTO giveaways (guild_id, channel_id, message_id, prize, winner_count, end_time, host_id, ended, participants, options) VALUES (?, ?, 77, 'Old', 1, 1, ?, 0, '[11]', NULL)", (GID, CHAN, HOST))
        cog = gcog.GiveawaysCog(self.bot)
        await cog.check_giveaways.coro(cog)
        self.assertEqual(gw.options(await gw.get(self.db, GID, 77))["winners"], [A])
        i = self.interaction(HOST)
        await cog.create_giveaway.callback(cog, i, "Kulcs", "1h")
        self.assertIn("discord.com/channels/100/200/", self.said(i))
        ga = (await gw.running(self.db, GID))[0]
        for command in (cog.pause_giveaway, cog.end_giveaway, cog.reroll_giveaway):
            i = self.interaction(HOST)
            await command.callback(cog, i, str(ga["message_id"]))
            self.assertNotIn("find this", self.said(i))
        i = self.interaction(HOST)
        await cog.edit_giveaway.callback(cog, i, "https://discord.com/channels/100/200/77")
        self.assertIn("already ended", self.said(i))
        await cog.list_giveaways.callback(cog, self.interaction(HOST))


class Question(Base):
    async def setup_question(self, kinds, **more):
        await self.db.update_extras(GID, question_enabled=1, question_channel_id=CHAN, question_kinds=json.dumps(kinds), **more)
        return await extras.load(self.db, GID)

    async def test_number_tries_and_reward(self):
        cfg = await self.setup_question(["number"], question_reward=40)
        self.assertEqual(await self.db.guilds_with("question_enabled"), [GID])
        self.assertIsNone(await qs.post(self.bot, self.guild, cfg, date(2026, 12, 1)))
        now = qs.state(await extras.load(self.db, GID))
        number, mid = int(now["answer"][0]), now["message_id"]
        self.assertIn("whole number", await qs.answer(self.bot, GID, A, mid, "sok", "en"))
        wrong = 1 if number > 50 else 100
        self.assertIn("bigger" if number > 50 else "smaller", await qs.answer(self.bot, GID, A, mid, str(wrong), "en"))
        self.assertIn("+40", await qs.answer(self.bot, GID, A, mid, str(number), "en"))
        self.assertIn("already", await qs.answer(self.bot, GID, A, mid, str(number), "en"))
        row = await self.db.fetch_one("SELECT wallet FROM economy WHERE user_id = ?", (A,))
        self.assertEqual(row["wallet"], 40)
        for _ in range(qs.TRIES["number"]):
            last = await qs.answer(self.bot, GID, B, mid, str(wrong), "en")
        self.assertIn("next question", last)
        self.assertIn("no tries", await qs.answer(self.bot, GID, B, mid, str(number), "en"))
        self.assertIn("closed", await qs.answer(self.bot, GID, B, 1, "5", "en"))
        await qs.post(self.bot, self.guild, await extras.load(self.db, GID), date(2026, 12, 2))
        closed = self.channels[CHAN].get_partial_message.return_value.edit.await_args.kwargs["embed"].description
        self.assertIn(f"**{number}**", closed)
        self.assertIn(f"<@{A}>", closed)

    async def test_own_questions_first_and_review(self):
        cog = qcog.QuestionCog(self.bot)
        i = self.interaction(A)
        await cog.receive(i, "Melyik  év?", "1848", "hu")
        self.assertIn("moderátor", self.said(i))
        self.assertEqual((await self.db.list_questions(GID, "waiting"))[0]["text"], "Melyik év?")
        cfg = await self.setup_question(["own", "opinion"])
        self.assertIsNone(await qs.post(self.bot, self.guild, cfg, date(2026, 12, 1)))
        self.assertEqual(qs.state(await extras.load(self.db, GID))["kind"], "opinion")   # not approved yet
        page = await cog.review_page(GID, "en")
        view = page["view"]
        i = self.interaction(HOST)
        await view.step(i, "approved")
        await qs.post(self.bot, self.guild, await extras.load(self.db, GID), date(2026, 12, 2))
        now = qs.state(await extras.load(self.db, GID))
        self.assertEqual((now["kind"], now["answer"]), ("own", ["1848"]))
        self.assertIn("right", await qs.answer(self.bot, GID, B, now["message_id"], "1848", "en"))
        self.assertEqual(await self.db.list_questions(GID, "approved"), [])
        for _ in range(qs.MAX_WAITING + 1):
            i = self.interaction(A)
            await cog.receive(i, "Még egy kérdés?", "", "en")
        self.assertIn("waiting for review", self.said(i))
        await self.db.update_extras(GID, question_submit=0)
        self.assertFalse(await cog.may_send(self.interaction(B), "en"))
        self.assertTrue(await cog.may_send(self.interaction(HOST), "en"))

    async def test_daily_once_trivia_and_songs(self):
        cog = qcog.QuestionCog(self.bot)
        await self.setup_question(["trivia"], question_hour=0)
        await cog.daily.coro(cog)
        await cog.daily.coro(cog)
        self.assertEqual(len(self.sent), 1)
        now = qs.state(await extras.load(self.db, GID))
        self.assertEqual(len(now["choices"]), 4)
        self.assertIn("right", await qs.answer(self.bot, GID, A, now["message_id"], str(now["choices"].index(now["answer"][0])), "en"))
        song = guess.Song("Bohemian Rhapsody", "Queen", "https://a/b.m4a", "https://a/c.jpg", "https://a/d")
        with patch.object(guess, "pick", AsyncMock(return_value=(song, b"0000ftyp" + b"x" * 20000))):
            self.assertIsNone(await qs.post(self.bot, self.guild, await extras.load(self.db, GID), date(2026, 12, 3), "artist"))
        self.assertIn("file", self.sent[-1][2])
        now = qs.state(await extras.load(self.db, GID))
        self.assertIn("right", await qs.answer(self.bot, GID, C, now["message_id"], "queen", "en"))
        with patch.object(guess, "pick", AsyncMock(side_effect=webdata.WebError("down"))):
            self.assertEqual(await qs.post(self.bot, self.guild, await extras.load(self.db, GID), date(2026, 12, 4), "song"), "empty")


class Guessing(unittest.IsolatedAsyncioTestCase):
    def test_answers(self):
        self.assertTrue(guess.same("Blinding Lights", "blinding light"))
        self.assertTrue(guess.same("Halo (feat. Somebody) [Remix]", "halo"))
        self.assertTrue(guess.same("Azahriah", "azahria"))
        self.assertTrue(guess.same("Rómeó és Júlia", "romeo es julia"))
        self.assertTrue(guess.right(guess.artists("Desh, Azahriah & Young Fly"), "young fly"))
        self.assertTrue(guess.same("The Weeknd", "weeknd"))
        self.assertFalse(guess.same("7", "17"))
        self.assertFalse(guess.same("Hello", "Yellow"))
        self.assertTrue(guess.same("夜に駆ける", "夜に駆ける"))
        self.assertFalse(guess.same("Halo", ""))
        self.assertEqual(guess.hint("Bad Guy"), "B＿＿ G＿＿")

    async def test_chart_formats(self):
        entry = {"im:name": {"label": "Song"}, "im:artist": {"label": "Me"}, "im:image": [{"label": "https://i/1.png"}], "link": [{"attributes": {"type": "text/html", "href": "https://p"}}, {"attributes": {"type": "audio/x-m4a", "href": "https://s.m4a"}}]}
        self.assertEqual(guess.parse_itunes({"feed": {"entry": [entry, {}]}})[0].preview, "https://s.m4a")
        deezer = {"data": [{"title": "T", "artist": {"name": "N"}, "preview": "https://x.mp3", "album": {"cover_big": "https://c"}, "link": "https://l"}, {"title": "none"}]}
        self.assertEqual(len(guess.parse_deezer(deezer)), 1)
        with patch.object(guess, "get_json", AsyncMock(side_effect=[webdata.WebError("down"), deezer, b"x" * 20000])):
            song, sound = await guess.pick(None, "hu")
        self.assertEqual((song.artist, len(sound)), ("N", 20000))


class Namedays(Base):
    def test_calendar(self):
        self.assertIn("Bence", nd.names(date(2026, 3, 21)) + nd.names(date(2026, 3, 7)) + sum((nd.names(d) for d in nd.search("bence", date(2026, 1, 1))), []))
        self.assertEqual(nd.names(date(2028, 2, 24)), [])                       # leap year
        self.assertEqual(nd.names(date(2028, 2, 25)), nd.names(date(2027, 2, 24)))
        self.assertEqual(nd.names(date(2028, 2, 29)), nd.names(date(2027, 2, 28)))
        self.assertTrue(nd.search("adam", date(2026, 1, 1)))
        for cal in nd.CALENDARS:
            self.assertGreater(sum(bool(nd.names(date(2026, 1, 1) + timedelta(i), cal)) for i in range(365)), 300, cal)

    async def test_daily_message(self):
        day = next(d for d in (date(2026, 1, 1) + timedelta(i) for i in range(365)) if "Ádám" in nd.names(d))
        await self.db.set_nameday(GID, A, "Ádám")
        await self.db.update_extras(GID, nameday_enabled=1, nameday_channel_id=CHAN, nameday_format="text")
        await self.db.update_guild_settings(GID, language="hu")
        self.assertTrue(await ncog.run(self.bot, self.guild, await extras.load(self.db, GID), day))
        self.assertIn(f"Boldog névnapot, <@{A}>", self.sent[-1][2]["content"])
        await self.db.update_extras(GID, nameday_quiet=1)
        self.assertFalse(await ncog.run(self.bot, self.guild, await extras.load(self.db, GID), day + timedelta(1)))
        await self.db.update_extras(GID, nameday_format="image", nameday_message="{names} - {mentions}")
        self.assertTrue(await ncog.run(self.bot, self.guild, await extras.load(self.db, GID), day))
        self.assertIsInstance(self.sent[-1][2]["file"], discord.File)
        cog = ncog.NamedaysCog(self.bot)
        for command, args in ((cog.today, ()), (cog.search, ("Bence",)), (cog.set, ("bence",)), (cog.search, ("Xyzq",)), (cog.remove, ())):
            i = self.interaction(B)
            await command.callback(cog, i, *args)
            self.assertTrue(self.said(i))


class Invites(Base):
    def test_which_invite(self):
        self.assertEqual(inv.used({"a": (1, 5, 0), "b": (2, 6, 0)}, {"a": (1, 5, 0), "b": (3, 6, 0)}), ("b", 6))
        self.assertEqual(inv.used({"a": (0, 5, 1)}, {}), ("a", 5))                       # an invite for one person
        self.assertEqual(inv.used({"a": (0, 5, 0)}, {}), (None, None))                   # just deleted
        self.assertEqual(inv.used({"a": (0, 5, 0), "b": (0, 6, 0)}, {"a": (1, 5, 0), "b": (1, 6, 0)}), (None, None))
        self.assertEqual(inv.used(None, {"a": (4, 5, 0)}), (None, None))

    async def test_join_leave_and_counts(self):
        await self.db.update_extras(GID, invites_enabled=1, invites_channel_id=CHAN, invites_fake_days=7)
        cog = inv.InvitesCog(self.bot)
        one = SimpleNamespace(code="abc", uses=1, inviter=SimpleNamespace(id=HOST), max_uses=0)
        self.guild.invites = AsyncMock(return_value=[one])
        await cog.watch.coro(cog)
        self.members[A].display_avatar = self.members[B].display_avatar = SimpleNamespace(url="https://x/a.png")
        one.uses = 2
        await cog.on_member_join(self.members[A])
        self.assertIn(f"invited by <@{HOST}> (1 invites)", self.sent[-1][2]["embed"].description)
        one.uses, self.members[B].created_at = 3, discord.utils.utcnow()
        await cog.on_member_join(self.members[B])
        self.assertIn("New account", self.sent[-1][2]["embed"].description)
        self.assertEqual({k: v for k, v in (await cog.count(GID, HOST)).items() if k != "inviter_id"}, {"total": 2, "real": 1, "gone": 0, "fake": 1})
        await cog.on_member_remove(self.members[A])
        self.assertEqual((await cog.count(GID, HOST))["real"], 0)
        for command in (cog.show, cog.leaderboard):
            i = self.interaction(HOST)
            await command.callback(cog, i)
            self.assertIn("1", self.said(i))
        i = self.interaction(A)
        await cog.reset.callback(cog, i)
        self.assertIn("Manage Server", self.said(i))
        await cog.reset.callback(cog, self.interaction(HOST))
        self.assertEqual(await self.db.invite_counts(GID), [])


class Languages(Base):
    async def test_language_command(self):
        from bot.cogs.admin import AdminCog
        cog, i = AdminCog(self.bot), self.interaction(HOST)
        await cog.set_language.callback(cog, i, SimpleNamespace(value="hu", name="Magyar"))
        self.assertEqual([await self.db.get_language(GID, c) for c in (None, CHAN, NEWS)], ["hu"] * 3)


class Formats(Base):
    async def test_every_format(self):
        card = discord.Embed(title="Cím", description="Szia <@11>! **vastag**")
        cfg = await extras.load(self.db, GID)
        self.assertEqual((await cards.build(cfg, "text", card))["content"], "**Cím**\nSzia <@11>! **vastag**")
        self.assertIs((await cards.build(cfg, "embed", card))["embed"], card)
        picture = io.BytesIO()
        Image.new("RGB", (300, 200), "#ff0000").save(picture, "PNG")
        name = "a" * 32
        await self.db.add_media(GID, name, "advent", "image/png", picture.getvalue())
        await self.db.update_extras(GID, card_background=name)
        out = await cards.build(await extras.load(self.db, GID), "image", card, self.members[A], self.guild, "<@11>", self.db)
        self.assertEqual(out["content"], "<@11>")
        with Image.open(out["file"].fp) as img:
            r, g, _b = img.convert("RGB").getpixel((img.width - 5, 5))
            self.assertGreater(r, g + 40)
        await self.db.execute("UPDATE media SET created_at = 0")
        await self.db.prune_media(GID)
        self.assertIsNotNone(await self.db.get_media(GID, name))   # still in use

    async def test_welcome_as_picture(self):
        from bot.cogs.welcome import WelcomeCog
        await self.db.update_guild_settings(GID, welcome_enabled=1, welcome_channel_id=CHAN)
        await self.db.update_extras(GID, welcome_format="image")
        self.members[A].display_avatar = SimpleNamespace(url="https://x/a.png")
        with patch.object(cards.bi, "fetch", AsyncMock(return_value=None)):
            await WelcomeCog(self.bot).on_member_join(self.members[A])
        self.assertIn("file", self.sent[-1][2])


class Tools(Base):
    def test_codes(self):
        for name, (encode, decode) in tt.CODES.items():
            text = "sos help 42" if name == "morse" else "Árvíztűrő tükörfúrógép 🎉"
            self.assertEqual(decode(encode(text)), text, name)
        self.assertEqual(tt.CODES["base64"][1]("SGVsbG8"), "Hello")   # without padding
        for name, bad in (("base64", "%%%"), ("hex", "zz"), ("binary", "0102"), ("morse", "......."), ("base64", "/////w==")):
            with self.assertRaises((ValueError, KeyError)):
                tt.CODES[name][1](bad)

    def test_pieces(self):
        text = "Ez egy mondat. " * 40 + "x" * 400
        parts = tt.pieces(text)
        self.assertTrue(all(0 < len(p) <= 190 for p in parts))
        self.assertEqual("".join("".join(parts).split()), "".join(text.split()))

    async def test_commands_answer(self):
        cog, i = tt.TextToolsCog(self.bot), self.interaction()
        await cog.decode.callback(cog, i, SimpleNamespace(value="base64"), "SGVsbG8=")
        self.assertIn("Hello", self.said(i))
        i = self.interaction()
        await cog.decode.callback(cog, i, SimpleNamespace(value="hex"), "nope")
        self.assertIn("valid hex", self.said(i))

    def test_effects(self):
        self.assertEqual(effects.rate("nightcore"), 1.25)
        self.assertEqual((effects.rate(None), effects.chain(None)), (1.0, []))
        self.assertIn("alimiter", effects.EFFECTS["earrape"].filters)

    async def test_effect_file(self):
        self.assertIsNone(await convert(b"not a sound", "8d"))
        self.assertIsNone(await convert(b"#EXTM3U\n#EXTINF:1,\nfile:///etc/passwd\n", "8d"))

    def test_addresses(self):
        for bad in ("127.0.0.1", "10.0.0.5", "169.254.169.254", "::1", "192.168.1.1", "0.0.0.0"):
            self.assertFalse(webdata.public(bad), bad)
        self.assertTrue(webdata.public("1.1.1.1"))
        for bad in ("file:///etc/passwd", "ftp://a.hu", "http://user:pw@a.hu", "javascript:alert(1)"):
            with self.assertRaises(webdata.WebError):
                webdata.address(bad)
        self.assertTrue(downloads.allowed("https://www.youtube.com/watch?v=dQw4w9WgXcQ"))
        self.assertFalse(downloads.allowed("https://youtube.com.evil.hu/watch?v=1"))
        self.assertFalse(downloads.allowed("http://127.0.0.1/a.mp4"))

    async def test_marriage(self):
        await self.db.marry(GID, A, B, 5)
        self.assertEqual((await self.db.get_marriage(GID, B))["partner_id"], A)
        await self.db.execute("DELETE FROM marriages WHERE user_id = ?", (A,))   # deleted their data
        self.assertIsNone(await self.db.get_marriage(GID, B))
        await self.db.marry(GID, A, B, 5)
        self.assertTrue(await self.db.divorce(GID, A))
        self.assertIsNone(await self.db.get_marriage(GID, B))


class Setup(Base):
    async def test_states_and_pages(self):
        await self.db.update_guild_settings(GID, welcome_enabled=1)
        states = await sv.load(self.bot, GID)
        self.assertEqual((states["welcome"], states["question"], states["levels"], states["logs"]), ("half", "off", "on", "off"))
        self.assertLessEqual(len(states), 25)
        for lang in ("en", "hu", "de", "ja"):
            card = await sv.home(self.bot, self.guild, lang)
            self.assertLess(len(card), 6000)
            for key in sv.MODULES:
                page, _data, state = await sv.page(self.bot, self.guild, lang, key)
                self.assertTrue(page.description)
                sv.SetupDashboardView(HOST, lang, states, GID, key, state)

    async def test_toggle_every_module(self):
        for key, module in sv.MODULES.items():
            if module.locked:   # verification: only /verify setup and the dashboard check its roles
                self.assertEqual(len(sv.SetupDashboardView(HOST, "en", await sv.load(self.bot, GID), GID, key).children), 2)
                continue
            view, i = sv.SetupDashboardView(HOST, "en", await sv.load(self.bot, GID), GID, key), self.interaction(HOST)
            changes = {k: v for k, v in ((module.channel, CHAN), (module.role, 50)) if k}
            if changes:
                await view.save(i, **changes)
            before = (await sv.load(self.bot, GID))[key]
            if module.switch:
                await view.toggle(i)
                self.assertNotEqual((await sv.load(self.bot, GID))[key], before, key)
            else:
                self.assertEqual(before, "on", key)

    def test_pages_exist(self):
        html = (Path(__file__).parent.parent / "bot/dashboard/static/index.html").read_text("utf-8")
        for key, module in sv.MODULES.items():
            self.assertIn(f'["{module.page}"', html, key)
            self.assertIn(module.feature, ft.FEATURES)


def _outside() -> dict:
    """What the outside services answer, by the beginning of the address. Shortened from their documentation."""
    skin = base64.b64encode(json.dumps({"textures": {"SKIN": {"url": "http://textures.minecraft.net/texture/1", "metadata": {"model": "slim"}}}}).encode()).decode()
    track = {"name": "Song", "artist": {"#text": "Me", "name": "Me"}, "album": {"#text": "Album"}, "url": "https://last.fm/x", "image": [{"#text": "https://i/1.png"}], "playcount": "12", "date": {"uts": "1700000000"}}
    return {
        "https://api.frankfurter.dev": {"base": "EUR", "rates": {"HUF": 400.0, "USD": 1.1}},
        "https://api.coingecko.com": {n: {"eur": 100.0, "usd": 110.0, "huf": 40000.0, "eur_24h_change": -1.5} for n in lookup.COINS.values()},
        "https://api.github.com/repos/": {"full_name": "a/b", "html_url": "https://github.com/a/b", "description": "x", "stargazers_count": 5, "forks_count": 1, "open_issues_count": 0, "language": "Python", "license": None,
                                          "pushed_at": "2026-01-01T00:00:00Z", "owner": {"avatar_url": "https://a/b.png"}},
        "https://api.github.com/users/": {"login": "a", "name": None, "html_url": "https://github.com/a", "avatar_url": "https://a/b.png", "public_repos": 3, "followers": 2, "created_at": "2020-01-01T00:00:00Z"},
        "https://store.steampowered.com/api/storesearch": {"items": [{"id": 440, "type": "app", "name": "TF2"}]},
        "https://store.steampowered.com/api/appdetails": {"440": {"success": True, "data": {"name": "TF2", "is_free": False, "header_image": "https://h/1.jpg", "short_description": "<b>Fun</b>", "developers": ["Valve"], "platforms": {"windows": True},
            "release_date": {"date": "2007"}, "price_overview": {"initial_formatted": "10€", "final_formatted": "5€", "discount_percent": 50}}}},
        "https://store.steampowered.com/appreviews": {"query_summary": {"total_positive": 90, "total_reviews": 100}},
        "https://api.steampowered.com": {"response": {"player_count": 1234}},
        "https://steamcommunity.com": b"<?xml version='1.0'?><profile><steamID64>76561197960287930</steamID64><steamID><![CDATA[Gabe]]></steamID><privacyState>public</privacyState><stateMessage>Online</stateMessage><memberSince>2003</memberSince></profile>",
        "https://fortnite-api.com/v1/map": {"data": {"images": {"pois": "https://m/1.png"}}},
        "https://fortnite-api.com/v2/shop": {"data": {"date": "2026-12-01T00:00:00Z", "entries": [{"finalPrice": 800, "layout": {"name": "Daily"}, "brItems": [{"name": "Skin"}]}, {"finalPrice": 500, "tracks": [{}]}]}},
        "https://fortnite-api.com/v2/stats": {"data": {"account": {"name": "Ninja"}, "battlePass": {"level": 5}, "stats": {"all": {"overall": {"wins": 5, "matches": 10, "winRate": 50.0, "kills": 7, "kd": 1.4, "minutesPlayed": 120}}}}},
        "https://api.mojang.com": {"id": "a" * 32, "name": "Notch"},
        "https://sessionserver.mojang.com": {"id": "a" * 32, "name": "Notch", "properties": [{"name": "textures", "value": skin}]},
        "https://api.hypixel.net": {"success": True, "player": {"networkExp": 100000, "newPackageRank": "MVP_PLUS", "karma": 5, "firstLogin": 1500000000000, "stats": {"Bedwars": {"wins_bedwars": 3}}}},
        "https://ws.audioscrobbler.com": {"user": {"name": "Me", "url": "https://last.fm/me", "playcount": "99", "registered": {"unixtime": "1500000000"}, "image": []}, "recenttracks": {"track": [track]}, "topartists": {"artist": [track]}, "toptracks": {"track": [track]}, "topalbums": {"album": track}},
        "https://api.mcsrvstat.us": {"online": True, "motd": {"clean": ["Hi"]}, "players": {"online": 1, "max": 5}, "version": "1.21", "icon": "data:image/png;base64,AAAA"},
        "https://nekos.best": {"results": [{"url": "https://n/1.gif", "anime_name": "X"}]},
        "https://emojik.vercel.app": b"\x89PNG" + b"0" * 50,
        "https://ipwho.is": {"success": True, "country": "Hungary", "flag": {"emoji": "x"}, "connection": {"isp": "Y", "asn": 5}, "timezone": {"id": "Europe/Budapest"}},
        "https://discord.com/api": {"id": "555", "bot_public": True, "description": "Hello"},
    }


class Lookups(Base):
    """Every command with made-up answers of the outside services, then with services that are down."""

    async def both(self, module, calls, needs_all=True):
        data = _outside()

        async def answer(_session, url, **_kwargs):
            return next(v for k, v in data.items() if url.startswith(k))
        for command, cog, args in calls:
            for down in (False, True):
                i = self.interaction()
                fake = AsyncMock(side_effect=webdata.WebError("down")) if down else answer
                with patch.object(module, "get_json", fake), patch.object(minecraft, "get_json", fake):
                    try:
                        await command.callback(cog, i, *args)
                    except webdata.WebError:   # answered by the global error handler
                        self.assertTrue(down, command.qualified_name)
                        continue
                self.assertTrue(i.response.send_message.await_count or i.followup.send.await_count, command.qualified_name)
                if not down:
                    self.assertNotIn("❌", self.said(i), command.qualified_name)

    async def test_lookups(self):
        c = lookup.LookupCog(self.bot)
        pick = lambda v: SimpleNamespace(value=v, name=v)  # noqa: E731
        await self.db.set_lastfm(A, "me")
        with patch.multiple(lookup.Config, LASTFM_API_KEY="k", HYPIXEL_API_KEY="k", FORTNITE_API_KEY="k"):
            await self.both(lookup, [(c.convert, c, ("eur", "huf", 10.0)), (c.convert, c, ("btc", "huf", 1.0)), (c.crypto, c, ()), (c.crypto, c, ("ltc",)), (c.repo, c, ("https://github.com/a/b",)), (c.hub_user, c, ("a",)),
                                     (c.steam_game, c, ("tf2",)), (c.steam_user, c, ("gabe",)), (c.fortnite_map, c, ()), (c.fortnite_shop, c, ()), (c.fortnite_user, c, ("Ninja",)), (c.hypixel_user, c, ("Notch",)),
                                     (c.fm_set, c, ("me",)), (c.fm_now, c, ()), (c.fm_recent, c, ()), (c.fm_top, c, (pick("artists"),)), (c.fm_top, c, (pick("albums"), pick("overall"))), (c.fm_profile, c, ())])
        i = self.interaction()
        with patch.object(lookup.Config, "HYPIXEL_API_KEY", ""):
            await c.hypixel_user.callback(c, i, "Notch")
        self.assertTrue(i.response.send_message.await_args.kwargs["ephemeral"])

    @unittest.skip("needs limits that this edition does not have")
    async def test_minecraft_fun_web(self):
        c = minecraft.MinecraftCog(self.bot)
        await self.both(minecraft, [(c.randomserver, c, ()), (c.server, c, ("mc.hypixel.net",)), (c.skin, c, ("Notch",)), (c.user, c, ("Notch",)), (c.achievement, c, ("jó napod lett",))])
        f = fun.FunCog(self.bot)
        await self.both(fun, [(fun.FunCog.roleplay.get_command("kiss"), f, (self.members[B],)), (f.emojimix, f, ("😀", "🔥")), (f.rate, f, ()), (f.rateserver, f, ()), (f.ship, f, (self.members[B],)), (f.rizz, f, (self.members[B],)),
                              (f.marriage, f, ()), (f.spotifylyrics, f, ("a|b", "Song", "Me"))])
        w = websites.WebsitesCog(self.bot)
        await self.both(websites, [(w.ip, w, ("1.1.1.1",))])
        i = self.interaction()
        await w.download_site.callback(w, i, "https://example.com")
        self.assertIn("Premium", self.said(i))
        i = self.interaction()
        await w.download.callback(w, i, "https://youtu.be/x", None, True, SimpleNamespace(value="mp4"))
        self.assertTrue(i.response.send_message.await_args.kwargs["ephemeral"])

    async def test_marry(self):
        f, i = fun.FunCog(self.bot), self.interaction(A)
        i.original_response = AsyncMock(return_value=MagicMock(edit=AsyncMock()))
        await f.marry.callback(f, i, self.members[B])
        view = i.response.send_message.await_args.kwargs["view"]
        self.assertFalse(await view.interaction_check(self.interaction(C)))
        yes = self.interaction(B)
        await view.children[0].callback(yes)
        self.assertEqual((await self.db.get_marriage(GID, A))["partner_id"], B)

    async def test_bot_invite(self):
        from bot.cogs import utility
        cog, other = utility.UtilityCog(self.bot), SimpleNamespace(id=5, bot=True, name="Other", display_avatar=SimpleNamespace(url="https://x/a.png"))
        for public, word in ((True, "is public"), (False, "isn't public")):
            i = self.interaction()
            with patch.object(utility, "get_json", AsyncMock(return_value={"id": "5", "bot_public": public})):
                await cog.invite.callback(cog, i, other)
            self.assertIn(word, self.said(i))

    async def test_songs_in_a_channel(self):
        from bot.cogs import games
        cog = games.GamesCog(self.bot)
        song = guess.Song("Halo", "Beyoncé", "https://a/b.m4a", "https://a/c.jpg", "")
        i = self.interaction(A)
        i.followup.send = AsyncMock(return_value=MagicMock(edit=AsyncMock()))
        with patch.object(guess, "pick", AsyncMock(return_value=(song, b"x" * 20000))):
            task = asyncio.create_task(cog.song.callback(cog, i))
            await asyncio.sleep(.05)
            busy = self.interaction(B)
            await cog.artist.callback(cog, busy)
            self.assertIn("already running", self.said(busy))
            view = i.followup.send.await_args.kwargs["view"]
            wrong = self.interaction(B)
            await view.guess(wrong, "Yellow")
            self.assertIn("try again", self.said(wrong))
            await view.guess(self.interaction(B), "halo")
            await asyncio.wait_for(task, 2)
        self.assertIn("Beyoncé - Halo", view.message.edit.await_args.kwargs["embed"].description)
        self.assertEqual(cog._songs, set())


class Help(unittest.IsolatedAsyncioTestCase):
    async def test_pages(self):
        from bot.cogs import help as hp
        from bot.core.bot import CommunityBot
        bot = CommunityBot()
        try:
            for name in ("lookup", "giveaways", "fun", "help"):
                await bot.load_extension(f"bot.cogs.{name}")
            for lang in ("en", "hu", "de", "ja"):
                data = hp.groups(bot.tree, lang)
                for topic in (None, 0):
                    layout = hp.HelpLayout(bot, 1, data, lang, True, topic)
                    self.assertLess(layout.content_length(), 4000)
                    self.assertLessEqual(layout.total_children_count, 40)
                    self.assertLess(len(hp.HelpView(bot, 1, data, lang, True, topic).card()), 6000)
                for n, group in enumerate(data):
                    for page in range(hp.topic_pages(group)):
                        self.assertLess(sum(map(len, hp.topic_text(group, lang, page))), 3800)
                for group in data:
                    for name, _text, _lock, _premium in group["commands"]:
                        self.assertIsNotNone(hp.command_text(bot.tree, data, name, lang), name)
            data = hp.groups(bot.tree, "hu")
            self.assertIn("csoport parancsai", hp.command_text(bot.tree, data, "/fun", "hu"))
            self.assertIn("nem kötelező", hp.command_text(bot.tree, data, "giveaway create", "hu"))
            self.assertIsNone(hp.command_text(bot.tree, data, "nope", "hu"))
        finally:
            await bot.close()


if __name__ == "__main__":
    unittest.main()
