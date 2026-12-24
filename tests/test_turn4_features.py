"""Advent calendar, Premium look, fake permissions, uploads, roadmap and testimonials, Obscura and the casino limit."""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord
from PIL import Image

os.environ.setdefault("DISCORD_TOKEN", "test")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot.cogs.casino import CasinoCog
from bot.core import fake_permissions as fp
from bot.core.database import Database
from bot.core.guild_commands import CommandLanguages
from bot.dashboard import obscura
from bot.services import advent as ad, premium_look as pl
from config import Config
from tests import test_public_and_games as pub
from tests.test_dashboard import ADMIN, CHAN, GID, NOBODY, OWNER, ROLE, make_guild

NOW = datetime(2026, 12, 22, 12, tzinfo=timezone.utc)


def png(size=(300, 200), colour="#3344ff") -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, colour).save(out, "PNG")
    return out.getvalue()


class TempDb(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "t.db")
        await self.db.connect()

    async def asyncTearDown(self):
        await self.db.close()
        self.tmp.cleanup()


class AdventRules(unittest.TestCase):
    def test_states(self):
        cal, day = ad.defaults(date(2026, 12, 22)), date(2026, 12, 22)
        self.assertEqual(cal["start"], "2026-12-01")
        self.assertEqual([ad.door_state(cal, n, day) for n in (21, 22, 23)], ["late", "open", "locked"])
        self.assertEqual(ad.door_state({**cal, "catchup": False}, 21, day), "missed")
        self.assertEqual(ad.door_state(cal, 21, date(2027, 1, 1)), "missed")
        self.assertEqual(ad.default_start(date(2026, 12, 25)), date(2027, 12, 1))

    def test_time_zone(self):
        late = datetime(2026, 12, 23, 23, 30, tzinfo=timezone.utc)
        self.assertEqual(ad.today({"timezone": "Europe/Budapest"}, late), date(2026, 12, 24))
        self.assertEqual(ad.today({"timezone": "America/New_York"}, late), date(2026, 12, 23))

    def test_closed_doors_keep_their_secret(self):
        cal = ad.defaults(date(2026, 12, 22))
        doors = ad.member_view(cal, GID, date(2026, 12, 22), {3: cal["rewards"][2]})
        self.assertEqual(sorted(d["day"] for d in doors), list(range(1, 25)))
        self.assertEqual([d["day"] for d in doors if d["gift"]], [3])
        self.assertEqual([d["day"] for d in doors], [d["day"] for d in ad.member_view(cal, GID, date(2026, 12, 5), {})])

    def test_picture(self):
        for days, theme in ((1, "easter"), (24, "christmas"), (31, "halloween")):
            cal = ad.load({"data": json.dumps({"days": days, "theme": theme, "image": "own"})}, date(2026, 12, 22))
            with Image.open(io.BytesIO(ad.render(cal, ad.member_view(cal, 1, date(2026, 12, 5), {1: cal["rewards"][0]}), "Ő" * 80, "x", {"own": png()}))) as img:
                self.assertEqual((img.format, img.width), ("JPEG", 1200))

    def test_validation(self):
        guild, good = make_guild(), {**ad.defaults(date(2026, 12, 22)), "enabled": True}
        guild.get_role(ROLE).permissions = discord.Permissions.none()
        self.assertEqual(ad.validate(guild, good)["days"], 24)
        for change in ({"theme": "x"}, {"start": "tomorrow"}, {"days": 32}, {"days": True}, {"channel_id": "5"}, {"timezone": "Mars"}, {"image": "nope"}):
            with self.assertRaises(ad.AdventInvalid, msg=change):
                ad.validate(guild, {**good, **change}, None, set())
        for reward in ({"coins": -1}, {"coins": 0, "xp": 0}, {"role_id": "99"}, {"text": "x" * 501}):
            with self.assertRaises(ad.AdventInvalid) as caught:
                ad.validate(guild, {**good, "rewards": [{"coins": 1, "xp": 1}, {"coins": 1, "xp": 1, **reward}, *good["rewards"][2:]]})
            self.assertEqual(caught.exception.day, 2)
        guild.get_role(ROLE).permissions = discord.Permissions(ban_members=True)
        with self.assertRaises(ad.AdventInvalid):   # nobody may hide a moderator role behind a door
            ad.validate(guild, {**good, "rewards": [{"coins": 1, "xp": 0, "role_id": str(ROLE)}, *good["rewards"][1:]]})


class AdventOpening(TempDb):
    async def test_paid_once_without_premium_bonus(self):
        role = SimpleNamespace(id=ROLE, name="Elf")
        member = SimpleNamespace(roles=[], add_roles=AsyncMock())
        guild = SimpleNamespace(get_member=lambda u: member if u == ADMIN else None, get_role=lambda r: role, fetch_member=AsyncMock(side_effect=discord.NotFound(SimpleNamespace(status=404, reason=""), "")))
        bot = SimpleNamespace(db=self.db, get_guild=lambda g: guild if g == GID else None)

        async def fails(uid, day, key):
            with self.assertRaises(ad.AdventError) as caught:
                await ad.open_door(bot, uid, GID, day, NOW)
            self.assertEqual(str(caught.exception), key)

        await fails(ADMIN, 1, "disabled")
        cal = {**ad.defaults(date(2026, 12, 22)), "enabled": True}
        cal["rewards"][21] = {"coins": 500, "xp": 40, "role_id": str(ROLE), "text": "hi", "image": ""}
        await self.db.save_advent(GID, cal)
        await self.db.add_premium(GID, 30, OWNER)
        await fails(NOBODY, 22, "not_member")
        await fails(ADMIN, 23, "locked")
        await fails(ADMIN, 99, "no_door")
        gift = await ad.open_door(bot, ADMIN, GID, 22, NOW)
        self.assertEqual((gift["coins"], gift["xp"], gift["role"]), (500, 40, "Elf"))
        member.add_roles.assert_awaited_once()
        await fails(ADMIN, 22, "already")
        self.assertEqual(await self.db.wallet(GID, ADMIN), 500)
        self.assertEqual(await self.db.advent_opened(GID, cal["start"]), {22: 1})


class AdventInDiscord(TempDb):
    async def test_calendar_message_and_doors(self):
        from bot.cogs.advent import AdventCog
        role, member = SimpleNamespace(id=ROLE, name="Elf"), SimpleNamespace(roles=[], add_roles=AsyncMock())
        channel = MagicMock(spec=discord.TextChannel)
        channel.id, channel.send = CHAN, AsyncMock(return_value=SimpleNamespace(id=77))
        guild = SimpleNamespace(id=GID, name="G", get_member=lambda u: member, get_role=lambda r: role, get_channel=lambda c: channel)
        cog = AdventCog(SimpleNamespace(db=self.db, get_guild=lambda g: guild))
        today = datetime.now(timezone.utc).date()

        def interaction():
            return SimpleNamespace(guild=guild, user=SimpleNamespace(id=5), response=SimpleNamespace(defer=AsyncMock()), followup=SimpleNamespace(send=AsyncMock()), edit_original_response=AsyncMock())
        first = interaction()
        await cog.show(first)
        self.assertIn("no advent calendar", first.followup.send.await_args.args[0])
        for days, buttons in ((24, 24), (25, 25), (31, 0)):
            cal = ad.load({"data": json.dumps({"enabled": True, "days": days, "start": today.isoformat(), "timezone": "UTC"})})
            cal["rewards"][0].update(text="**Code**", image="")
            await self.db.save_advent(GID, cal)
            i = interaction()
            await cog.show(i)
            view = i.followup.send.await_args.kwargs["view"]
            rows = view.to_components()
            self.assertLessEqual(len(rows), 5)
            self.assertEqual(sum(c["type"] == 2 for r in rows for c in r["components"]), buttons)
            if buttons:
                self.assertEqual([c.label for c in view.children if not c.disabled], ["1"])
        i = interaction()
        await cog.choose(i, 1)
        reveal = i.edit_original_response.await_args.kwargs["embeds"][-1]
        self.assertIn("**Code**", reveal.description)
        i = interaction()
        await cog.choose(i, 1)
        self.assertIn("already", i.followup.send.await_args.args[0])
        await cog.publish(guild, channel)
        sent = channel.send.await_args.kwargs
        self.assertEqual(sent["view"].children[0].custom_id, "advent:open")
        self.assertEqual((await self.db.get_advent(GID))["message_id"], 77)
        channel.get_partial_message.assert_not_called()
        channel.get_partial_message.return_value.delete = AsyncMock()
        await cog.publish(guild, channel)
        channel.get_partial_message.return_value.delete.assert_awaited_once()


class PremiumLook(TempDb):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.me = SimpleNamespace(nick=None, edit=AsyncMock())
        self.guild = SimpleNamespace(id=GID, me=self.me)
        asset = SimpleNamespace(key="k", url="u", replace=lambda **k: SimpleNamespace(read=AsyncMock(return_value=png((64, 64)))))
        user = SimpleNamespace(id=1, display_avatar=asset, banner=None)
        self.bot = SimpleNamespace(db=self.db, user=user, fetch_user=AsyncMock(return_value=user), get_guild=lambda g: self.guild)
        self.look = pl.PremiumLook(self.bot)
        self.patch = patch.object(pl, "branding", dict)
        self.patch.start()

    async def asyncTearDown(self):
        self.patch.stop()
        await super().asyncTearDown()

    def sent(self):
        call = self.me.edit.await_args
        self.me.edit.reset_mock()
        return {k: v for k, v in (call.kwargs if call else {}).items() if k != "reason"}

    @unittest.skip("needs limits that this edition does not have")
    async def test_the_whole_life_of_a_subscription(self):
        await self.look.sweep()
        self.assertEqual(self.sent(), {})   # never Premium: the bot is left alone
        await self.db.add_premium(GID, 30, OWNER)
        await self.look.sweep()
        first = self.sent()
        self.assertEqual(first["nick"], "Vantiq Premium")
        self.assertTrue(first["avatar"].startswith(b"\x89PNG") and first["banner"].startswith(b"\x89PNG"))
        await self.look.sweep()
        self.assertEqual(self.sent(), {})   # nothing changed, nothing is sent
        await self.db.add_media(GID, "a" * 32, "avatar", "image/png", b"mine")
        await self.db.update_guild_settings(GID, bot_avatar_url="a" * 32, bot_bio="Hello")
        await self.db.update_extras(GID, bot_nickname="Robi")
        await self.look.sweep()
        self.assertEqual(self.sent(), {"nick": "Robi", "avatar": b"mine", "bio": "Hello"})
        await self.db.execute("UPDATE premium_guilds SET expires_at = 5")   # simply ran out
        await self.look.sweep()
        self.assertEqual(self.sent(), {"nick": None, "avatar": None, "banner": None, "bio": None})
        await self.db.add_premium(GID, 30, OWNER)
        await self.look.sweep()
        back = self.sent()
        self.assertEqual((back["nick"], back["avatar"], back["bio"]), ("Robi", b"mine", "Hello"))

    @unittest.skip("needs limits that this edition does not have")
    async def test_name_forbidden_still_changes_the_pictures(self):
        refused = discord.Forbidden(SimpleNamespace(status=403, reason="no"), "Missing Permissions")
        self.me.edit.side_effect = [refused, None]
        await self.db.add_premium(GID, 30, OWNER)
        self.assertIn("Becenév", await self.look.apply(self.guild))
        self.assertNotIn("nick", self.sent())

    async def test_old_nickname_is_kept(self):
        self.me.nick = "Our bot"
        await self.db.add_premium(GID, 30, OWNER)
        await self.look.apply(self.guild)
        self.assertNotIn("nick", self.sent())
        self.assertEqual((await self.db.get_extras(GID))["bot_nickname"], "Our bot")

    def test_uploads(self):
        data, mime = pl.prepare_upload(png((3000, 1000)), "banner")
        with Image.open(io.BytesIO(data)) as img:
            self.assertEqual((mime, img.size), ("image/jpeg", (1360, 480)))
        for bad in (b"<svg/>", png((8, 8)), b""):
            with self.assertRaises(ValueError):
                pl.prepare_upload(bad, "avatar")


class FakePermissionTests(TempDb):
    def member(self, uid, *roles):
        role = lambda i, position: {"id": str(i), "name": "r", "permissions": "0", "position": position, "color": 0, "hoist": False, "managed": False, "mentionable": False}  # noqa: E731
        state = MagicMock(shard_count=1, member_cache_flags=discord.MemberCacheFlags.none())
        guild = discord.Guild(state=state, data={"id": str(GID), "name": "g", "owner_id": "1", "roles": [role(GID, 0), role(ROLE, 1)]})
        user = {"id": str(uid), "username": "u", "discriminator": "0", "avatar": None, "global_name": None}
        return discord.Member(state=state, guild=guild, data={"user": user, "roles": [str(r) for r in roles], "joined_at": None, "deaf": False, "mute": False, "flags": 0})

    async def test_check(self):
        fp.install()
        bot = SimpleNamespace(db=self.db, command_languages=MagicMock())
        fakes = fp.FakePermissions(bot)
        await fakes.load()

        def ask(member, need, real=0):
            command = SimpleNamespace(root_parent=None, default_permissions=need)
            i = SimpleNamespace(guild_id=GID, user=member, permissions=discord.Permissions(real), command=command, guild=member.guild, _permissions=real)
            fp._granted.set(None)
            return fakes.check(i), i

        ban = discord.Permissions(ban_members=True)
        self.assertEqual(ask(self.member(5), ban)[0], 0)   # not used on this server: Discord decides
        await fakes.save(GID, ROLE, ban.value | discord.Permissions(administrator=True).value)
        self.assertEqual(fp.names(fakes.guilds[GID][ROLE]), ["ban_members"])   # Administrator is cut off
        bot.command_languages.changed.assert_called_once_with(GID)
        mod, other = self.member(5, ROLE), self.member(6)
        self.assertEqual(ask(other, ban)[0], ban.value)
        self.assertEqual(ask(other, None)[0], 0)
        missing, i = ask(mod, ban)
        self.assertEqual((missing, i._permissions), (0, ban.value))
        self.assertTrue(mod.guild_permissions.ban_members)          # inside this command
        self.assertFalse(other.guild_permissions.ban_members)
        self.assertNotEqual(ask(mod, discord.Permissions(administrator=True))[0], 0)
        self.assertEqual(ask(other, ban, ban.value)[0], 0)          # a real permission still counts
        fakes.open.add(GID)
        await fakes.save(GID, ROLE, 0)
        self.assertEqual(ask(other, ban)[0], ban.value)             # still guarded until Discord has the restricted list again
        fp._granted.set(None)
        self.assertFalse(mod.guild_permissions.ban_members)

    async def test_registered_list(self):
        commands = CommandLanguages(SimpleNamespace(fake_permissions=None))
        commands._base = [{"name": "ban", "description": "x", "type": 1, "default_member_permissions": 4}, {"name": "owner", "description": "x", "type": 1, "default_member_permissions": 8}]
        self.assertEqual([c["default_member_permissions"] for c in commands.payload("en")], [4, 8])
        self.assertEqual([c["default_member_permissions"] for c in commands.payload("en", True)], [None, 8])


class Casino(TempDb):
    @unittest.skip("needs limits that this edition does not have")
    async def test_premium_has_no_limit(self):
        cog = CasinoCog(SimpleNamespace(db=self.db))
        await self.db.add_coins(GID, 5, 10**9)

        async def bet(amount):
            cog._last.clear()
            i = SimpleNamespace(guild_id=GID, user=SimpleNamespace(id=5), response=SimpleNamespace(send_message=AsyncMock()))
            return await cog._start(i, amount) is not None
        self.assertFalse(await bet(50_001))
        self.assertTrue(await bet(50_000))
        await self.db.add_premium(GID, 1, OWNER)
        self.assertTrue(await bet(900_000_000))
        self.assertFalse(await bet(900_000_000))   # the wallet stays the limit
        self.assertFalse(await bet(5))


class GamesMigration(unittest.IsolatedAsyncioTestCase):
    async def test_games_off_becomes_the_command_switch(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(Path(tmp) / "t.db")
            await db.connect()
            await db.update_extras(1, games_enabled=0, games_reward=5)
            await db.update_extras(2, games_enabled=1)
            await db.close()
            await db.connect()
            self.assertEqual(json.loads((await db.get_guild_settings(1))["disabled_commands"]), ["game"])
            self.assertEqual(json.loads((await db.get_guild_settings(2))["disabled_commands"]), [])
            self.assertEqual(await db.get_extras(1), {"games_reward": 5})
            await db.close()


class ObscuraTests(unittest.TestCase):
    def test_agents(self):
        for bad in ("Mozilla/5.0 (compatible; GPTBot/1.1)", "HTTrack 3.0", "claudebot"):
            self.assertTrue(obscura.blocked(bad, "/"), bad)
        for good in ("Mozilla/5.0 (Windows NT 10.0) Chrome/140", "Mozilla/5.0 (compatible; Discordbot/2.0; +https://discordapp.com)", "Twitterbot/1.0", "Googlebot/2.1", ""):
            self.assertFalse(obscura.blocked(good, "/"), good)
        self.assertFalse(obscura.blocked("GPTBot", "/callback"))
        self.assertIn("User-agent: GPTBot\nDisallow: /", obscura.robots())


class Http(pub.PublicHttp):
    test_open_ticket_ceiling = test_incidents = test_pages_use_versioned_files = None   # run in their own module

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.guild = self.bot.guilds[0]
        self.guild.get_role(ROLE).permissions = discord.Permissions.none()
        self.bot.command_languages = MagicMock()
        self.bot.fake_permissions = fp.FakePermissions(self.bot)

    @unittest.skip("needs limits that this edition does not have")
    async def test_previews_and_robots(self):
        async with self.client() as s:
            async with s.get(self.base + "/premium") as r:
                html = await r.text()
            self.assertIn('property="og:title" content="Premium | Vantiq"', html)
            self.assertIn("summary_large_image", html)
            async with s.get(self.base + "/static/og/premium.png") as r:
                self.assertEqual((r.status, r.content_type), (200, "image/png"))
            async with s.get(self.base + "/", headers={"User-Agent": "GPTBot/1.0"}) as r:
                self.assertEqual(r.status, 403)
            async with s.get(self.base + "/robots.txt", headers={"User-Agent": "GPTBot/1.0"}) as r:
                self.assertEqual(r.status, 200)
            async with s.get(self.base + "/holidays", allow_redirects=False) as r:
                self.assertEqual((r.status, r.headers["Location"]), (301, "/advent"))

    @unittest.skip("needs limits that this edition does not have")
    async def test_upload(self):
        url = f"{self.base}/api/guild/{GID}/upload?kind="
        async with self.client(NOBODY) as s, s.post(url + "advent", data=png()) as r:
            self.assertEqual(r.status, 403)
        async with self.client(ADMIN) as s:
            async with s.post(url + "avatar", data=png()) as r:
                self.assertEqual(r.status, 400)   # bot pictures are Premium
            async with s.post(url + "advent", data=b"nope") as r:
                self.assertEqual(r.status, 400)
            async with s.post(url + "advent", data=b"x" * (pl.MAX_UPLOAD + 1)) as r:
                self.assertEqual(r.status, 413)
            async with s.post(url + "advent", data=png()) as r:
                body = await r.json()
        async with self.client() as s:
            async with s.get(self.base + body["url"]) as r:
                self.assertEqual((r.status, r.content_type, r.headers["X-Content-Type-Options"]), (200, "image/jpeg", "nosniff"))
            async with s.get(f"{self.base}/media/{GID}/{'0' * 32}") as r:
                self.assertEqual(r.status, 404)

    async def test_advent_api(self):
        url = f"{self.base}/api/guild/{GID}/advent"
        async with self.client(ADMIN) as s:
            async with s.get(url) as r:
                cal = (await r.json())["calendar"]
            cal.update(enabled=True, channel_id=str(CHAN), start=datetime.now(timezone.utc).date().isoformat(), timezone="UTC")
            async with s.post(url, json={**cal, "rewards": [{"coins": 0, "xp": 0}, *cal["rewards"][1:]]}) as r:
                self.assertEqual((r.status, (await r.json())["day"]), (400, 1))
            async with s.post(url, json=cal) as r:
                self.assertEqual(r.status, 200, await r.text())
            async with s.post(url + "/preview", json=cal) as r:
                self.assertTrue((await r.json())["image"].startswith("data:image/jpeg"))
            async with s.get(self.base + "/api/advent") as r:
                view = (await r.json())["calendar"]
            self.assertNotIn("rewards", view)
            self.assertTrue(all(d["gift"] is None for d in view["doors"]))
            for day, error in ((2, "locked"), (1, None), (1, "already")):
                async with s.post(self.base + "/api/advent/open", json={"guild_id": str(GID), "day": day}) as r:
                    self.assertEqual((await r.json()).get("error"), error)
        async with self.client() as s, s.get(self.base + "/api/advent") as r:
            self.assertEqual((await r.json())["logged_in"], False)
        async with self.client() as s, s.post(self.base + "/api/advent/open", json={"guild_id": str(GID), "day": 1}) as r:
            self.assertEqual(r.status, 401)

    async def test_fake_permissions_need_a_real_admin(self):
        url, admin = f"{self.base}/api/guild/{GID}/permissions", self.guild.get_member(ADMIN)
        admin.guild_permissions.administrator = False
        async with self.client(ADMIN) as s:   # Manage Server is enough for the dashboard, not for this
            async with s.get(url) as r:
                self.assertFalse((await r.json())["editable"])
            async with s.post(url, json={"roles": {str(ROLE): ["ban_members"]}}) as r:
                self.assertEqual(r.status, 403)
            admin.guild_permissions.administrator = True
            async with s.post(url, json={"roles": {str(ROLE): ["administrator"]}}) as r:
                self.assertEqual(r.status, 400)
            async with s.post(url, json={"roles": {str(ROLE): ["ban_members"]}}) as r:
                self.assertEqual((await r.json())["roles"], {str(ROLE): ["ban_members"]})
            async with s.post(url, json={"roles": {}}) as r:
                self.assertEqual((await r.json())["roles"], {})

    async def test_roadmap_and_testimonials(self):
        url = self.base + "/api/admin/site/"
        async with self.client(ADMIN) as s, s.post(url + "roadmap", json={"title": "x", "status": "done"}) as r:
            self.assertEqual(r.status, 403)
        async with self.client(OWNER) as s:
            ids = []
            for title in ("A", "B"):
                async with s.post(url + "roadmap", json={"title": title, "status": "planned"}) as r:
                    ids.append((await r.json())["id"])
            async with s.post(url + "roadmap", json={"title": "", "status": "planned"}) as r:
                self.assertEqual(r.status, 400)
            async with s.post(url + "roadmap", json={"order": ids[::-1]}) as r:
                self.assertEqual(r.status, 200)
            async with s.post(url + "testimonial", json={"user_id": "123456789012345678", "text": "Nice", "rank": "Owner"}) as r:
                self.assertEqual(r.status, 200)
            async with s.delete(f"{url}roadmap/{ids[0]}") as r:
                self.assertEqual(r.status, 200)
        async with self.client() as s, s.get(self.base + "/api/site") as r:
            data = await r.json()
        self.assertEqual([x["title"] for x in data["roadmap"]], ["B"])
        self.assertEqual([(x["text"], x["rank"], "user_id" in x) for x in data["testimonials"]], [("Nice", "Owner", False)])


if __name__ == "__main__":
    unittest.main()
