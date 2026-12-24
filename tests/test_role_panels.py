"""Button Role / Reaction Role rendszer: hierarchia, csatorna jogok, toggle, race, exclusive,
restart utáni persistent gomb, törölt üzenet, dashboard API (backend validáció + jogosultság)."""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import discord

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from _rolepanel_fakes import (  # noqa: E402
    ADMIN_ID, BOT_ID, GID, MOD_ID, MSG_ID, NOEMBED_CH, NOSEND_CH, OWNER_ID, ROLES_CH, USER_ID,
    FakeGuild, make_bot, make_interaction,
)
from bot.core.database import Database  # noqa: E402
from bot.services import role_panels as rp  # noqa: E402
from config import Config  # noqa: E402


def panel_body(guild: FakeGuild, *roles, channel=ROLES_CH, exclusive=False, **extra):  # noqa: ANN001,ANN002,ANN003,ANN201
    body = {"name": "Teszt panel", "channel_id": str(channel), "title": "🎭 Válassz rangot",
            "description": "Kattints a gombokra.", "color": "#5865F2", "exclusive": exclusive,
            "buttons": [{"role_id": str(r.id), "label": r.name, "emoji": "🎮", "style": "primary"} for r in roles]}
    body.update(extra)
    return body


class RoleChecks(unittest.TestCase):
    def setUp(self) -> None:
        self.g = FakeGuild()

    def test_bot_without_manage_roles_rejected(self) -> None:
        g = FakeGuild(bot_perms=discord.Permissions.none())
        check = rp.check_role_assignable(g, g.gamer)
        self.assertFalse(check.ok)
        self.assertEqual(check.code, "bot_no_manage_roles")

    def test_role_above_bot_rejected_with_instructions(self) -> None:
        check = rp.check_role_assignable(self.g, self.g.above)
        self.assertFalse(check.ok)
        self.assertEqual(check.code, "hierarchy")
        self.assertIn("Ezt a rangot a Vantiq nem tudja kiosztani", check.message)
        self.assertIn("Helyezd a Vantiq rangját a „Above Vantiq” rang fölé", check.message)

    def test_role_below_bot_assignable(self) -> None:
        self.assertTrue(rp.check_role_assignable(self.g, self.g.gamer).ok)

    def test_hierarchy_example_from_spec(self) -> None:
        # Admin > Vantiq > Gamer > Member -> ok ; Admin > Gamer > Vantiq > Member -> not ok
        self.g.gamer.position = 11
        self.assertEqual(rp.check_role_assignable(self.g, self.g.gamer).code, "hierarchy")
        self.g.gamer.position = 2
        self.assertTrue(rp.check_role_assignable(self.g, self.g.gamer).ok)

    def test_everyone_rejected(self) -> None:
        self.assertEqual(rp.check_role_assignable(self.g, self.g.everyone).code, "everyone")

    def test_managed_and_bot_role_rejected(self) -> None:
        self.assertEqual(rp.check_role_assignable(self.g, self.g.managed).code, "managed")
        self.assertEqual(rp.check_role_assignable(self.g, self.g.vantiq).code, "managed")

    def test_deleted_role_rejected(self) -> None:
        role = self.g.gamer
        self.g.delete_role(role)
        self.assertEqual(rp.check_role_assignable(self.g, role).code, "role_missing")
        self.assertEqual(rp.check_role_assignable(self.g, None).code, "role_missing")

    def test_admin_permission_role_blocked(self) -> None:
        self.assertEqual(rp.check_role_assignable(self.g, self.g.adminrole).code, "admin_role")

    def test_executor_cannot_put_role_above_himself(self) -> None:
        # moderator (top: Mod pos 8) may not publish Gamer? Gamer pos 2 < 8 -> ok; Red etc. ok
        self.assertTrue(rp.check_executor_can_grant(self.g, self.g.moderator, self.g.gamer).ok)
        self.g.gamer.position = 9  # above Mod but still under Vantiq
        self.assertEqual(rp.check_executor_can_grant(self.g, self.g.moderator, self.g.gamer).code,
                         "executor_hierarchy")
        owner = SimpleNamespace(id=OWNER_ID)
        self.assertTrue(rp.check_executor_can_grant(self.g, owner, self.g.gamer).ok)  # type: ignore[arg-type]

    def test_channel_permissions(self) -> None:
        g = self.g
        self.assertEqual(rp.missing_channel_permissions(g.get_channel(ROLES_CH), g.me), [])
        self.assertEqual(rp.missing_channel_permissions(g.get_channel(NOSEND_CH), g.me), ["Send Messages"])
        self.assertEqual(rp.missing_channel_permissions(g.get_channel(NOEMBED_CH), g.me), ["Embed Links"])
        self.assertIn("Attach Files", rp.missing_channel_permissions(g.get_channel(NOSEND_CH), g.me, attach_files=True))

    def test_can_manage_panels(self) -> None:
        g = self.g
        self.assertTrue(rp.can_manage_panels(g.admin, g))
        self.assertTrue(rp.can_manage_panels(g.moderator, g))
        self.assertFalse(rp.can_manage_panels(g.user, g))
        self.assertFalse(rp.can_manage_panels(None, g))


class Validation(unittest.TestCase):
    def setUp(self) -> None:
        self.g = FakeGuild()

    def validate(self, body, executor=None):  # noqa: ANN001,ANN201
        return rp.validate_panel(self.g, body, executor=executor or self.g.admin)

    def test_valid_panel(self) -> None:
        v = self.validate(panel_body(self.g, self.g.gamer, self.g.red))
        self.assertTrue(v.ok, v.errors)
        self.assertEqual(v.draft.color, 0x5865F2)
        self.assertEqual([b.role_id for b in v.draft.buttons], [self.g.gamer.id, self.g.red.id])

    def test_channel_without_send_messages_rejected(self) -> None:
        v = self.validate(panel_body(self.g, self.g.gamer, channel=NOSEND_CH))
        self.assertFalse(v.ok)
        self.assertEqual(v.channel_missing, ["Send Messages"])
        self.assertIn("A Vantiq nem tud ebbe a csatornába írni", v.errors["channel_id"])
        self.assertIn("• Send Messages", v.errors["channel_id"])

    def test_channel_without_embed_links_rejected(self) -> None:
        v = self.validate(panel_body(self.g, self.g.gamer, channel=NOEMBED_CH))
        self.assertFalse(v.ok)
        self.assertEqual(v.channel_missing, ["Embed Links"])

    def test_images_need_attach_files_on_custom_instance(self) -> None:
        body = panel_body(self.g, self.g.gamer, channel=NOEMBED_CH, image_url="https://example.com/a.png")
        with patch.object(Config, "BOT_PLATFORM", "dawgcord"):
            v = self.validate(body)
        self.assertIn("Attach Files", v.channel_missing)

    def test_role_errors_per_button(self) -> None:
        g = self.g
        v = self.validate(panel_body(g, g.gamer, g.above, g.everyone, g.managed, g.gamer))
        self.assertNotIn("buttons.0.role_id", v.errors)
        self.assertIn("Vantiq nem tudja kiosztani", v.errors["buttons.1.role_id"])
        self.assertIn("@everyone", v.errors["buttons.2.role_id"])
        self.assertIn("integráció", v.errors["buttons.3.role_id"])
        self.assertIn("már szerepel", v.errors["buttons.4.role_id"])

    def test_limits_and_fields(self) -> None:
        g = self.g
        body = panel_body(g, g.gamer)
        body["buttons"] = body["buttons"] * (rp.MAX_BUTTONS + 1)
        self.assertIn("legfeljebb 25", self.validate(body).errors["buttons"])
        bad = panel_body(g, g.gamer, title="", color="zöld", thumbnail_url="http://x.hu/a.png")
        bad["buttons"][0].update(label="", emoji="", style="purple")
        errors = self.validate(bad).errors
        for key in ("title", "color", "thumbnail_url", "buttons.0.label", "buttons.0.style"):
            self.assertIn(key, errors)
        self.assertIn("buttons", self.validate(panel_body(g)).errors)

    def test_emoji_parsing(self) -> None:
        self.assertEqual(rp.parse_emoji("🎮"), "🎮")
        self.assertEqual(rp.parse_emoji("<:pepe:123456789012345678>"), "<:pepe:123456789012345678>")
        for bad in ("abc", "🎮 🎮", "<:x:1>", "x" * 70):
            with self.assertRaises(ValueError):
                rp.parse_emoji(bad)
        with self.assertRaises(ValueError):
            rp.parse_emoji("<:pepe:123456789012345678>", lambda _i: False)

    def test_foreign_button_ids_never_rebound(self) -> None:
        body = panel_body(self.g, self.g.gamer)
        body["buttons"][0]["id"] = 999  # belongs to another panel
        v = rp.validate_panel(self.g, body, executor=self.g.admin, existing_button_ids={1, 2})
        self.assertIsNone(v.draft.buttons[0].id)


class DbCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "t.db"
        self.db = Database(self.path)
        await self.db.connect()
        self.g = FakeGuild()
        self.bot = make_bot(self.db, self.g)
        rp._member_locks.clear()

    async def asyncTearDown(self) -> None:
        await self.db.close()
        self.tmp.cleanup()

    async def make_panel(self, *roles, exclusive=False, publish=True) -> tuple[int, list[int]]:  # noqa: ANN002
        v = rp.validate_panel(self.g, panel_body(self.g, *roles, exclusive=exclusive), executor=self.g.admin)
        self.assertTrue(v.ok, v.errors)
        pid = await self.db.create_role_panel(GID, ADMIN_ID, v.draft.as_row(), v.draft.button_rows())
        if publish:
            await self.db.set_role_panel_message(pid, ROLES_CH, MSG_ID, "published")
        panel = await self.db.get_role_panel(pid)
        return pid, [b["id"] for b in panel["buttons"]]


class Repository(DbCase):
    async def test_failed_publish_snapshot_restores_old_button_ids(self) -> None:
        g = self.g
        pid, old_ids = await self.make_panel(g.gamer, g.red)
        snapshot = await self.db.get_role_panel(pid, GID)
        assert snapshot is not None
        replacement = [{"id": old_ids[0], "role_id": g.blue.id, "label": "Blue", "emoji": None,
                        "style": "primary"}]
        draft = rp.PanelDraft("changed", ROLES_CH, "changed title", "", 0x123456,
                              None, None, None, False, [])
        await self.db.update_role_panel(pid, draft.as_row(), replacement)
        self.assertNotEqual([b["id"] for b in (await self.db.get_role_panel(pid))["buttons"]], old_ids)
        await self.db.restore_role_panel_snapshot(snapshot)
        restored = await self.db.get_role_panel(pid, GID)
        self.assertEqual([b["id"] for b in restored["buttons"]], old_ids)
        self.assertEqual([b["custom_id"] for b in restored["buttons"]],
                         [b["custom_id"] for b in snapshot["buttons"]])
        self.assertEqual((restored["message_id"], restored["status"]), (MSG_ID, "published"))

    async def test_stable_custom_ids_and_update(self) -> None:
        g = self.g
        pid, (b1, b2) = await self.make_panel(g.gamer, g.red)
        panel = await self.db.get_role_panel(pid, GID)
        self.assertEqual(panel["buttons"][0]["custom_id"], f"vantiq:rolepanel:{pid}:{b1}")
        self.assertIsNone(await self.db.get_role_panel(pid, GID + 1))  # other guild can't read it
        # swap the two roles + reorder + add one: kept buttons keep their custom_id, no UNIQUE clash
        await self.db.update_role_panel(pid, {**rp.PanelDraft(
            "n", ROLES_CH, "t", "", 1, None, None, None, False, []).as_row()}, [
            {"id": b2, "role_id": g.gamer.id, "label": "G", "emoji": None, "style": "danger"},
            {"id": b1, "role_id": g.red.id, "label": "R", "emoji": None, "style": "success"},
            {"id": None, "role_id": g.blue.id, "label": "B", "emoji": "🔵", "style": "primary"},
        ])
        panel = await self.db.get_role_panel(pid, GID)
        self.assertEqual([b["id"] for b in panel["buttons"]][:2], [b2, b1])
        self.assertEqual([b["custom_id"] for b in panel["buttons"]][:2],
                         [rp.make_custom_id(pid, b2), rp.make_custom_id(pid, b1)])
        self.assertEqual(panel["buttons"][2]["custom_id"], rp.make_custom_id(pid, panel["buttons"][2]["id"]))
        # removing a button deletes it
        await self.db.update_role_panel(pid, panel | {"exclusive": 0}, [
            {"id": b1, "role_id": g.red.id, "label": "R", "emoji": None, "style": "success"}])
        self.assertEqual([b["id"] for b in (await self.db.get_role_panel(pid))["buttons"]], [b1])
        self.assertIsNone(await self.db.get_role_panel_button(pid, b2))

    async def test_delete_cascades(self) -> None:
        pid, (b1,) = await self.make_panel(self.g.gamer)
        self.assertFalse(await self.db.delete_role_panel(pid, GID + 1))
        self.assertTrue(await self.db.delete_role_panel(pid, GID))
        self.assertIsNone(await self.db.get_role_panel_button(pid, b1))


class Toggle(DbCase):
    async def toggle(self, pid: int, bid: int, member=None, message_id=MSG_ID):  # noqa: ANN001,ANN201
        return await rp.toggle_panel_role(self.bot, self.g, member or self.g.user, pid, bid, message_id)

    async def test_click_adds_then_removes(self) -> None:
        pid, (bid,) = await self.make_panel(self.g.gamer)
        r1 = await self.toggle(pid, bid)
        self.assertTrue(r1.ok)
        self.assertEqual(r1.action, "added")
        self.assertEqual(r1.message, "✅ Megkaptad a(z) **Gamer** rangot.")
        self.assertIn(self.g.gamer, self.g.user.roles)
        r2 = await self.toggle(pid, bid)
        self.assertEqual(r2.action, "removed")
        self.assertEqual(r2.message, "➖ A(z) **Gamer** rang eltávolítva.")
        self.assertNotIn(self.g.gamer, self.g.user.roles)
        self.assertEqual(self.g.user.calls, [("add", (self.g.gamer.id,)), ("remove", (self.g.gamer.id,))])

    async def test_double_click_has_no_race(self) -> None:
        pid, (bid,) = await self.make_panel(self.g.gamer)
        self.g.user.gate = asyncio.Event()
        first = asyncio.create_task(self.toggle(pid, bid))
        await asyncio.sleep(0.05)  # first click is inside add_roles now
        second = await self.toggle(pid, bid)
        self.assertFalse(second.ok)
        self.assertEqual(second.message, rp.BUSY_MESSAGE)
        self.g.user.gate.set()
        self.assertEqual((await first).action, "added")
        self.assertEqual(self.g.user.calls, [("add", (self.g.gamer.id,))])  # exactly one change
        self.assertEqual(rp._member_locks, {})  # lock entry cleaned up
        self.g.user.gate = None
        self.assertEqual((await self.toggle(pid, bid)).action, "removed")

    async def test_exclusive_panel_swaps_roles(self) -> None:
        g = self.g
        pid, (red, blue, green) = await self.make_panel(g.red, g.blue, g.green, exclusive=True)
        await self.toggle(pid, red)
        res = await self.toggle(pid, blue)
        self.assertEqual(res.action, "added")
        self.assertEqual([r.name for r in res.removed], ["Red"])
        self.assertIn("Levéve: **Red**", res.message)
        self.assertIn(g.blue, g.user.roles)
        self.assertNotIn(g.red, g.user.roles)
        self.assertEqual(g.user.calls[-2:], [("remove", (g.red.id,)), ("add", (g.blue.id,))])

    async def test_non_exclusive_keeps_other_roles(self) -> None:
        g = self.g
        pid, (red, blue) = await self.make_panel(g.red, g.blue)
        await self.toggle(pid, red)
        await self.toggle(pid, blue)
        self.assertTrue({g.red, g.blue} <= set(g.user.roles))

    async def test_runtime_hierarchy_change_rejected(self) -> None:
        pid, (bid,) = await self.make_panel(self.g.gamer)
        self.g.gamer.position = 15  # admin moved Gamer above Vantiq after the panel was created
        res = await self.toggle(pid, bid)
        self.assertFalse(res.ok)
        self.assertIn("Vantiq nem tudja kiosztani", res.message)
        self.assertEqual(self.g.user.calls, [])

    async def test_bot_lost_manage_roles_at_runtime(self) -> None:
        pid, (bid,) = await self.make_panel(self.g.gamer)
        self.g.me.guild_permissions = discord.Permissions.none()
        res = await self.toggle(pid, bid)
        self.assertFalse(res.ok)
        self.assertIn("Manage Roles", res.message)

    async def test_role_deleted_after_creation(self) -> None:
        pid, (bid,) = await self.make_panel(self.g.gamer)
        self.g.delete_role(self.g.gamer)
        res = await self.toggle(pid, bid)
        self.assertFalse(res.ok)
        self.assertIn("már nem létezik", res.message)

    async def test_missing_message_id_is_only_allowed_for_verified_fallback(self) -> None:
        pid, (bid,) = await self.make_panel(self.g.gamer)
        strict = await self.toggle(pid, bid, message_id=None)
        self.assertFalse(strict.ok)
        self.assertEqual(strict.message, rp.STALE_MESSAGE)

        fallback = await rp.toggle_panel_role(
            self.bot, self.g, self.g.user, pid, bid, None,
            allow_missing_message_id=True, interaction_channel_id=ROLES_CH,
        )
        self.assertTrue(fallback.ok)
        self.assertEqual(fallback.action, "added")
        self.assertIn(self.g.gamer, self.g.user.roles)

        # An omitted message is accepted only in the panel's configured channel.
        self.g.user.roles = [self.g.everyone, self.g.member_role]
        wrong_channel = await rp.toggle_panel_role(
            self.bot, self.g, self.g.user, pid, bid, None,
            allow_missing_message_id=True, interaction_channel_id=ROLES_CH + 99,
        )
        self.assertFalse(wrong_channel.ok)
        self.assertEqual(wrong_channel.message, rp.STALE_MESSAGE)

    async def test_forged_or_stale_custom_ids(self) -> None:
        pid, (bid,) = await self.make_panel(self.g.gamer)
        other, (obid,) = await self.make_panel(self.g.red)
        self.assertEqual((await self.toggle(pid, obid)).message, rp.STALE_MESSAGE)  # button of another panel
        self.assertEqual((await self.toggle(9999, bid)).message, rp.STALE_MESSAGE)
        self.assertEqual((await self.toggle(pid, bid, message_id=MSG_ID + 5)).message, rp.OUTDATED_MESSAGE)
        other_guild = FakeGuild()
        other_guild.id = GID + 1
        res = await rp.toggle_panel_role(self.bot, other_guild, other_guild.user, pid, bid, MSG_ID)
        self.assertEqual(res.message, rp.STALE_MESSAGE)

    async def test_discord_forbidden_is_friendly(self) -> None:
        pid, (bid,) = await self.make_panel(self.g.gamer)
        self.g.user.fail_with = discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Missing Permissions")
        res = await self.toggle(pid, bid)
        self.assertFalse(res.ok)
        self.assertIn("megtagadta", res.message)
        self.assertEqual(rp._member_locks, {})


class PersistentButton(DbCase):
    async def test_restart_keeps_buttons_working(self) -> None:
        pid, (bid,) = await self.make_panel(self.g.gamer)
        await self.db.close()  # "bot stops"

        from bot.core.bot import CommunityBot
        from bot.views.role_views import RolePanelButton

        bot = CommunityBot()  # fresh process state, nothing cached from the previous run
        bot.db = Database(self.path)
        await bot.db.connect()
        self.db = bot.db  # closed by asyncTearDown
        await bot.register_persistent_views()
        store = bot._connection._view_store
        custom_id = rp.make_custom_id(pid, bid)
        matches = [(p.fullmatch(custom_id), cls) for p, cls in store._dynamic_items.items() if p.fullmatch(custom_id)]
        self.assertEqual(len(matches), 1)  # registered exactly once
        match, cls = matches[0]
        self.assertIs(cls, RolePanelButton)
        await bot.register_persistent_views()  # a second registration must not duplicate handlers
        self.assertEqual(sum(1 for p in store._dynamic_items if p.fullmatch(custom_id)), 1)

        interaction = make_interaction(bot, self.g, self.g.user)
        item = await cls.from_custom_id(interaction, None, match)
        await item.callback(interaction)
        self.assertIn(self.g.gamer, self.g.user.roles)
        text, kwargs = interaction.response.sent[0]
        self.assertEqual(text, "✅ Megkaptad a(z) **Gamer** rangot.")
        self.assertTrue(kwargs["ephemeral"])

    async def test_view_contains_only_dynamic_items(self) -> None:
        from bot.views.role_views import RolePanelButton, build_panel_view
        pid, _ = await self.make_panel(*(FakeGuild().roles[1:6]), publish=False)
        panel = await self.db.get_role_panel(pid)
        view = build_panel_view(panel)
        self.assertTrue(all(isinstance(i, RolePanelButton) for i in view.children))
        self.assertEqual([i.item.custom_id for i in view.children], [b["custom_id"] for b in panel["buttons"]])
        self.assertFalse(view.is_dispatchable() and any(not isinstance(i, RolePanelButton) for i in view.children))

    async def test_custom_instance_reply_is_ephemeral_and_self_deleting(self) -> None:
        pid, (bid,) = await self.make_panel(self.g.gamer)
        from bot.views.role_views import RolePanelButton
        interaction = make_interaction(self.bot, self.g, self.g.user)
        with patch.object(Config, "BOT_PLATFORM", "dawgcord"):
            await RolePanelButton(pid, bid).callback(interaction)
        _, kwargs = interaction.response.sent[0]
        self.assertTrue(kwargs["ephemeral"])
        self.assertIn("delete_after", kwargs)

    async def test_meowcord_fallback_listener(self) -> None:
        """Interaction without message components -> handled by the cog listener exactly once."""
        from bot.cogs.reaction_roles import ReactionRolesCog, rp_dispatchable_by_library
        pid, (bid,) = await self.make_panel(self.g.gamer)
        cog = ReactionRolesCog(self.bot)  # type: ignore[arg-type]
        custom_id = rp.make_custom_id(pid, bid)
        interaction = make_interaction(self.bot, self.g, self.g.user, message_id=None)
        interaction.type = discord.InteractionType.component
        interaction.data = {"custom_id": custom_id, "component_type": 2}
        self.assertFalse(rp_dispatchable_by_library(interaction, custom_id))
        await cog.on_interaction(interaction)
        self.assertIn(self.g.gamer, self.g.user.roles)
        # with the button present in message.components discord.py dispatches it -> the listener stays out
        interaction2 = make_interaction(self.bot, self.g, self.g.user)
        interaction2.type = discord.InteractionType.component
        interaction2.data = {"custom_id": custom_id, "component_type": 2}
        interaction2.message.components = [SimpleNamespace(children=[SimpleNamespace(custom_id=custom_id)])]
        self.assertTrue(rp_dispatchable_by_library(interaction2, custom_id))
        await cog.on_interaction(interaction2)
        self.assertEqual(interaction2.response.sent, [])

    async def test_legacy_button_verified_against_db(self) -> None:
        from bot.views.role_views import DynamicRoleButton
        await self.db.execute("INSERT INTO reaction_roles (guild_id, message_id, channel_id, role_id, label) "
                              "VALUES (?, ?, ?, ?, 'x')", (GID, MSG_ID, ROLES_CH, self.g.gamer.id))
        ok = make_interaction(self.bot, self.g, self.g.user)
        await DynamicRoleButton(self.g.gamer.id).callback(ok)
        self.assertIn(self.g.gamer, self.g.user.roles)
        forged = make_interaction(self.bot, self.g, self.g.user)
        await DynamicRoleButton(self.g.red.id).callback(forged)  # role_id not on that message
        self.assertNotIn(self.g.red, self.g.user.roles)
        self.assertEqual(forged.response.sent[0][0], rp.STALE_MESSAGE)


class MessageDeleted(DbCase):
    async def test_raw_delete_marks_missing(self) -> None:
        from bot.cogs.reaction_roles import ReactionRolesCog
        pid, _ = await self.make_panel(self.g.gamer)
        cog = ReactionRolesCog(self.bot)  # type: ignore[arg-type]
        await cog.on_raw_message_delete(SimpleNamespace(guild_id=GID, message_id=MSG_ID))
        self.assertEqual((await self.db.get_role_panel(pid))["status"], "missing")

    async def test_publish_resends_when_message_is_gone(self) -> None:
        pid, _ = await self.make_panel(self.g.gamer)
        ch = self.g.get_channel(ROLES_CH)
        nf = discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown Message")
        ch.get_partial_message.return_value.edit = AsyncMock(side_effect=nf)
        ch.send.return_value = SimpleNamespace(id=MSG_ID + 1, jump_url="x")
        await rp.publish_panel(self.bot, self.g, pid)  # type: ignore[arg-type]
        ch.send.assert_awaited_once()
        panel = await self.db.get_role_panel(pid)
        self.assertEqual((panel["message_id"], panel["status"]), (MSG_ID + 1, "published"))
        self.assertIsNone(await rp.message_exists(self.g, {"channel_id": ROLES_CH}))  # type: ignore[arg-type]
        ch.fetch_message = AsyncMock(side_effect=nf)
        self.assertFalse(await rp.message_exists(self.g, panel))  # type: ignore[arg-type]

    async def test_publish_preflight_blocks_bad_channel_and_role(self) -> None:
        pid, _ = await self.make_panel(self.g.gamer, publish=False)
        self.g.channels_by_id[ROLES_CH].permissions_for = lambda _m: discord.Permissions(view_channel=True)
        with self.assertRaises(rp.PanelPublishError) as ctx:
            await rp.publish_panel(self.bot, self.g, pid)  # type: ignore[arg-type]
        self.assertIn("Send Messages", ctx.exception.missing)
        self.g.get_channel(ROLES_CH).send.assert_not_awaited()


# ============================================================================ dashboard HTTP
class DashboardRolePanels(unittest.IsolatedAsyncioTestCase):
    PORT = 18766

    async def asyncSetUp(self) -> None:
        from bot.dashboard import server
        self.server = server
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "t.db")
        await self.db.connect()
        self.g = FakeGuild()
        self.g.admin.guild_permissions = discord.Permissions.all()
        bot = MagicMock()
        bot.db, bot.guilds, bot.latency, bot.user = self.db, [self.g], 0.05, None
        bot.start_time = datetime.now(timezone.utc)
        bot.get_guild = lambda i: self.g if i == GID else None
        bot.get_emoji = lambda i: None
        bot.get_cog = lambda n: None
        bot.tree.get_commands.return_value = []
        self.patches = [patch.object(Config, "OWNER_ID", 1), patch.object(Config, "DASHBOARD_HOST", "127.0.0.1"),
                        patch.object(Config, "DASHBOARD_PORT", self.PORT), patch.object(Config, "BOT_PLATFORM", "discord")]
        for p in self.patches:
            p.start()
        self.dash = server.Dashboard(bot)
        await self.dash.start()
        self.base = f"http://127.0.0.1:{self.PORT}/api/guild/{GID}/rolepanels"
        rp._member_locks.clear()

    async def asyncTearDown(self) -> None:
        await self.dash.stop()
        for p in self.patches:
            p.stop()
        await self.db.close()
        self.tmp.cleanup()

    def client(self, uid: int) -> aiohttp.ClientSession:
        return aiohttp.ClientSession(cookies={self.server.COOKIE: self.server.sign(uid, 60, "session")},
                                     headers={"X-Vantiq": "1"})

    async def test_full_workflow(self) -> None:
        g = self.g
        async with self.client(ADMIN_ID) as s:
            async with s.get(self.base) as r:
                self.assertEqual(r.status, 200)
                data = await r.json()
            roles = {x["name"]: x for x in data["roles"]}
            self.assertTrue(roles["Gamer"]["assignable"])
            self.assertFalse(roles["Above Vantiq"]["assignable"])
            self.assertIn("Helyezd a Vantiq rangját", roles["Above Vantiq"]["reason"])
            chans = {c["name"]: c["missing"] for c in data["channels"]}
            self.assertEqual(chans, {"roles": [], "nosend": ["Send Messages"], "noembed": ["Embed Links"]})

            # channel without permission: validate warns, create is rejected by the backend
            async with s.post(f"{self.base}/validate", json=panel_body(g, g.gamer, channel=NOSEND_CH)) as r:
                v = await r.json()
                self.assertFalse(v["ok"])
                self.assertEqual(v["channel_missing"], ["Send Messages"])
            async with s.post(self.base, json=panel_body(g, g.gamer, channel=NOSEND_CH)) as r:
                self.assertEqual(r.status, 400)
            async with s.post(self.base, json=panel_body(g, g.above)) as r:
                self.assertEqual(r.status, 400)
                self.assertIn("buttons.0.role_id", (await r.json())["errors"])
            self.assertEqual(await self.db.count_role_panels(GID), 0)  # nothing created blindly
            g.get_channel(ROLES_CH).send.assert_not_awaited()

            # happy path: create + publish
            async with s.post(self.base, json=panel_body(g, g.gamer, g.red)) as r:
                body = await r.json()
                self.assertEqual(r.status, 200, body)
                self.assertEqual(body["message"], "✅ Role panel sikeresen létrehozva.")
            pid = body["panel"]["id"]
            send = g.get_channel(ROLES_CH).send
            send.assert_awaited_once()
            kwargs = send.await_args.kwargs
            self.assertEqual(kwargs["embed"].title, "🎭 Válassz rangot")
            ids = [c.custom_id for c in kwargs["view"].children]
            self.assertEqual(ids, [b["custom_id"] for b in body["panel"]["buttons"]])
            self.assertTrue(all(i.startswith(f"vantiq:rolepanel:{pid}:") for i in ids))

            # edit: keep button IDs, message is edited in place
            panel = body["panel"]
            edit = panel_body(g, g.gamer, g.red, title="Új cím")
            for i, b in enumerate(edit["buttons"]):
                b["id"] = panel["buttons"][i]["id"]
            edit["buttons"].reverse()
            async with s.post(f"{self.base}/{pid}", json=edit) as r:
                self.assertEqual(r.status, 200, await r.text())
                updated = (await r.json())["panel"]
            self.assertEqual([b["custom_id"] for b in updated["buttons"]],
                             [b["custom_id"] for b in reversed(panel["buttons"])])
            g.get_channel(ROLES_CH).get_partial_message.return_value.edit.assert_awaited()

            # message deleted on Discord -> list shows "missing"; resend fixes it
            nf = discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown Message")
            g.get_channel(ROLES_CH).fetch_message = AsyncMock(side_effect=nf)
            self.dash._panel_msg_checked.clear()
            async with s.get(self.base) as r:
                self.assertEqual((await r.json())["panels"][0]["status"], "missing")
            async with s.post(f"{self.base}/{pid}/publish", json={"resend": True}) as r:
                self.assertEqual(r.status, 200)
                self.assertEqual((await r.json())["panel"]["status"], "published")

            # delete with the original message
            async with s.delete(f"{self.base}/{pid}?delete_message=1") as r:
                self.assertTrue((await r.json())["ok"])
            g.get_channel(ROLES_CH).get_partial_message.return_value.delete.assert_awaited()
            self.assertEqual(await self.db.count_role_panels(GID), 0)

    async def test_permissions_enforced_in_backend(self) -> None:
        g = self.g
        # user can open the dashboard (Manage Server) but has no Manage Roles -> 403 on every role panel route
        g.moderator.guild_permissions = discord.Permissions(manage_guild=True)
        async with self.client(MOD_ID) as s:
            async with s.get(self.base) as r:
                self.assertEqual(r.status, 403)
            async with s.post(self.base, json=panel_body(g, g.gamer)) as r:
                self.assertEqual(r.status, 403)
        async with self.client(USER_ID) as s:
            async with s.get(self.base) as r:
                self.assertEqual(r.status, 403)
        # CSRF header required for writes
        async with aiohttp.ClientSession(cookies={self.server.COOKIE: self.server.sign(ADMIN_ID, 60, "session")}) as s:
            async with s.post(self.base, json=panel_body(g, g.gamer)) as r:
                self.assertEqual(r.status, 403)

    async def test_routes_registered_once(self) -> None:
        assert self.dash.runner is not None
        seen = [(r.method, r.resource.canonical) for r in self.dash.runner.app.router.routes()
                if r.resource is not None]
        self.assertEqual(len(seen), len(set(seen)))
        self.assertIn(("POST", f"/api/guild/{{gid}}/rolepanels"), seen)


if __name__ == "__main__":
    unittest.main()
