"""Invite logger: who invited whom. Compares the use counts of the server's invites on every join."""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from bot.core.bot import CommunityBot
from bot.core.features import running
from bot.core.reply_language import literal
from bot.core.texts import speaker
from bot.services import cards, extras

logger = logging.getLogger("bot.invites")
TEXT = speaker({
    "joined": ("📨 New member", "📨 Új tag", "📨 Neues Mitglied", "📨 新しいメンバー"),
    "in": ("{mention} joined, invited by {inviter} ({invites} invites). Code: {code}", "{mention} csatlakozott, meghívta: {inviter} ({invites} meghívás). Kód: {code}", "{mention} ist beigetreten, eingeladen von {inviter} ({invites} Einladungen). Code: {code}",
           "{mention} さんが参加しました。招待者: {inviter}（招待 {invites} 人）コード: {code}"),
    "vanity": ("{mention} joined with the server's own link.", "{mention} a szerver saját linkjével csatlakozott.", "{mention} ist über den eigenen Link des Servers beigetreten.", "{mention} さんがサーバー専用リンクから参加しました。"),
    "unknown": ("{mention} joined, but I can't see which invite was used.", "{mention} csatlakozott, de nem látszik, melyik meghívóval.", "{mention} ist beigetreten, aber die Einladung ist nicht zu erkennen.", "{mention} さんが参加しました。使用した招待は不明です。"),
    "bot": ("The bot {mention} was added.", "Hozzáadtak egy botot: {mention}", "Der Bot {mention} wurde hinzugefügt.", "Bot {mention} が追加されました。"),
    "young": ("⚠️ New account: {age} days old", "⚠️ Új fiók: {age} napos", "⚠️ Neues Konto: {age} Tage alt", "⚠️ 新しいアカウント: 作成から {age} 日"),
    "left": ("📤 Member left", "📤 Távozó tag", "📤 Mitglied gegangen", "📤 メンバー退出"),
    "out": ("**{name}** left. Invited by: {inviter}", "**{name}** kilépett. Meghívta: {inviter}", "**{name}** ist gegangen. Eingeladen von: {inviter}", "**{name}** さんが退出しました。招待者: {inviter}"),
    "nobody": ("unknown", "ismeretlen", "unbekannt", "不明"),
    "show": ("📨 {name}: **{real}** invites", "📨 {name}: **{real}** meghívás", "📨 {name}: **{real}** Einladungen", "📨 {name}: 招待 **{real}** 人"),
    "parts": ("{total} joined · {gone} left · {fake} new accounts", "{total} csatlakozott · {gone} kilépett · {fake} új fiók", "{total} beigetreten · {gone} gegangen · {fake} neue Konten", "参加 {total} · 退出 {gone} · 新規アカウント {fake}"),
    "board": ("📨 Top inviters", "📨 Legtöbb meghívás", "📨 Top-Einlader", "📨 招待ランキング"),
    "empty": ("Nobody has invited anyone yet.", "Még senki nem hívott meg senkit.", "Noch hat niemand jemanden eingeladen.", "まだ招待はありません。"),
    "info": ("{who} joined {when}, invited by {inviter} (code: {code}).", "{who} ekkor csatlakozott: {when}, meghívta: {inviter} (kód: {code}).", "{who} kam {when}, eingeladen von {inviter} (Code: {code}).", "{who} さんは {when} に参加しました。招待者: {inviter}（コード: {code}）"),
    "noinfo": ("I have no data about how {who} joined.", "Nincs adatom arról, hogyan csatlakozott {who}.", "Ich weiß nicht, wie {who} beigetreten ist.", "{who} さんの参加経路は記録がありません。"),
    "manage": ("You need the Manage Server permission.", "Ehhez Szerver kezelése jogosultság kell.", "Dafür brauchst du das Recht „Server verwalten“.", "「サーバー管理」権限が必要です。"),
    "need": ("I need the **Manage Server** permission to see the invites.", "A meghívók olvasásához nekem is kell a **Szerver kezelése** jogosultság.", "Ich brauche das Recht **Server verwalten**, um die Einladungen zu sehen.", "招待を確認するには、私に **サーバー管理** 権限が必要です。"),
    "set": ("✅ Invite logger is on: {channel}", "✅ A meghívó napló bekapcsolva: {channel}", "✅ Das Einladungsprotokoll ist an: {channel}", "✅ 招待ログをオンにしました: {channel}"),
    "off": ("Invite logger is off.", "A meghívó napló kikapcsolva.", "Das Einladungsprotokoll ist aus.", "招待ログをオフにしました。"),
    "reset": ("🗑️ Invites reset.", "🗑️ Meghívások nullázva.", "🗑️ Einladungen zurückgesetzt.", "🗑️ 招待数をリセットしました。"),
})
Snapshot = dict[str, tuple[int, int | None, int]]   # code: (uses, inviter, most uses)


def used(old: Snapshot | None, new: Snapshot) -> tuple[str | None, int | None]:
    """Which invite was used between two snapshots: (code, inviter)."""
    if old is None:
        return None, None
    more = [(code, who) for code, (uses, who, _) in new.items() if uses > (old[code][0] if code in old else 0)]
    if len(more) == 1:
        return more[0]
    if not more:   # an invite for one person disappears when it is used
        gone = [(code, who) for code, (uses, who, most) in old.items() if code not in new and most and uses + 1 >= most]
        if len(gone) == 1:
            return gone[0]
    return None, None   # several at once: better unknown than wrong


class InvitesCog(commands.Cog, name="Meghívók"):
    """Ki kit hívott meg: napló, számláló és ranglista."""

    invites = app_commands.Group(name="invites", description="Invite logger: who invited whom.", guild_only=True)

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot
        self.known: dict[int, Snapshot] = {}
        self.locks: dict[int, asyncio.Lock] = {}

    async def cog_load(self) -> None:
        self.watch.start()

    async def cog_unload(self) -> None:
        self.watch.cancel()

    async def snapshot(self, guild: discord.Guild) -> Snapshot | None:
        if not guild.me.guild_permissions.manage_guild:
            return None
        try:
            out: Snapshot = {i.code: (i.uses or 0, i.inviter.id if i.inviter else None, i.max_uses or 0) for i in await guild.invites()}
            if "VANITY_URL" in guild.features:
                own = await guild.vanity_invite()
                if own is not None:
                    out["*" + own.code] = (own.uses or 0, None, 0)
            return out
        except discord.HTTPException as exc:
            logger.info("A meghívók nem olvashatók (guild=%d): %s", guild.id, exc)
            return None

    @tasks.loop(minutes=1)
    async def watch(self) -> None:
        """First snapshot of servers where the logger was just turned on (or after a restart)."""
        on = set(await self.bot.db.guilds_with("invites_enabled"))
        for gid in on - self.known.keys():
            guild = self.bot.get_guild(gid)
            if guild is not None and not guild.unavailable:
                found = await self.snapshot(guild)
                if found is not None:
                    self.known[gid] = found
        for gid in self.known.keys() - on:
            del self.known[gid]

    @watch.before_loop
    async def _before(self) -> None:
        try:
            await self.bot.wait_until_ready()
        except RuntimeError:
            pass

    @commands.Cog.listener()
    async def on_invite_create(self, invite: discord.Invite) -> None:
        gid = getattr(invite.guild, "id", None)
        if gid in self.known:
            self.known[gid][invite.code] = (invite.uses or 0, invite.inviter.id if invite.inviter else None, invite.max_uses or 0)

    @commands.Cog.listener()
    async def on_invite_delete(self, invite: discord.Invite) -> None:
        # An invite for one person is deleted right before or after the join: leave the join time to see it.
        gid = getattr(invite.guild, "id", None)
        if gid in self.known and not (invite.code in self.known[gid] and self.known[gid][invite.code][2]):
            self.known[gid].pop(invite.code, None)

    async def count(self, guild_id: int, user_id: int | None) -> dict[str, int]:
        rows = await self.bot.db.invite_counts(guild_id, user_id) if user_id else []
        return rows[0] if rows else {"total": 0, "real": 0, "gone": 0, "fake": 0}

    async def compose(self, member: discord.Member, cfg: dict[str, Any], title: str, body: str, color: int) -> dict[str, Any]:
        card = discord.Embed(title=title, description=body, color=color)
        card.set_thumbnail(url=member.display_avatar.url)
        return await cards.build(cfg, cfg["invites_format"], card, member, member.guild, db=self.bot.db, kind="invites")

    @staticmethod
    def fill(cfg: dict[str, Any], lang: str, kind: str, values: dict[str, Any]) -> str:
        """The text of a join: the server's own one, or the ready-made one for this kind."""
        own = (cfg["invites_message"] or "").strip()
        if not own or kind == "bot":
            return TEXT(lang, kind, **values)
        for key, value in values.items():
            own = own.replace("{" + key + "}", str(value))
        return own

    async def post(self, member: discord.Member, cfg: dict[str, Any], title: str, body: str, lang: str, color: int) -> None:
        channel = member.guild.get_channel(int(cfg["invites_channel_id"] or 0))
        if not isinstance(channel, discord.TextChannel):
            return
        try:
            with literal():
                await channel.send(**await self.compose(member, cfg, title, body, color), allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as exc:
            logger.info("A meghívó napló üzenete nem ment ki (guild=%d): %s", member.guild.id, exc)

    async def language(self, guild_id: int, cfg: dict[str, Any]) -> str:
        return await self.bot.db.get_language(guild_id, int(cfg["invites_channel_id"] or 0) or None)

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        guild = member.guild
        cfg = await extras.load(self.bot.db, guild.id)
        if not cfg["invites_enabled"] or not running(self.bot, "invites"):
            return
        lang, code, who = await self.language(guild.id, cfg), None, None
        if not member.bot:
            async with self.locks.setdefault(guild.id, asyncio.Lock()):
                new = await self.snapshot(guild)
                if new is not None:
                    code, who = used(self.known.get(guild.id), new)
                    self.known[guild.id] = new
        age = (discord.utils.utcnow() - member.created_at).days
        young = age < int(cfg["invites_fake_days"] or 0)
        if who == member.id:
            who = None   # came back with their own invite
        if not member.bot:
            await self.bot.db.save_invite_join(guild.id, member.id, who, (code or "").lstrip("*") or None, int(time.time()), young)
        number = (await self.count(guild.id, who))["real"]
        kind = "bot" if member.bot else "vanity" if code and code.startswith("*") else "in" if who else "unknown"
        values = {"mention": member.mention, "username": member.name, "server": guild.name, "membercount": guild.member_count, "inviter": f"<@{who}>" if who else TEXT(lang, "nobody"), "invites": number, "code": (code or "-").lstrip("*")}
        body = self.fill(cfg, lang, kind, values)
        if young and not member.bot:
            body += "\n" + TEXT(lang, "young", age=age)
        await self.post(member, cfg, TEXT(lang, "joined"), body[:2000], lang, 0x3FB950)

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member) -> None:
        cfg = await extras.load(self.bot.db, member.guild.id)
        if not cfg["invites_enabled"] or member.bot or not running(self.bot, "invites"):
            return
        row = await self.bot.db.invite_left(member.guild.id, member.id, int(time.time()))
        if not cfg["invites_leave"]:
            return
        lang = await self.language(member.guild.id, cfg)
        who = f"<@{row['inviter_id']}>" if row and row["inviter_id"] else TEXT(lang, "nobody")
        await self.post(member, cfg, TEXT(lang, "left"), TEXT(lang, "out", name=discord.utils.escape_markdown(member.display_name), inviter=who), lang, 0x95A5A6)

    # ------------------------------------------------------------------ commands
    async def reply(self, interaction: discord.Interaction, body: str = "", embed: discord.Embed | None = None, hidden: bool = False) -> None:
        with literal():
            await interaction.response.send_message(body or None, ephemeral=hidden, allowed_mentions=discord.AllowedMentions.none(), **({"embed": embed} if embed else {}))

    @invites.command(name="show", description="How many members did you or someone else invite?")
    @app_commands.describe(member="Whose invites? (empty = yours)")
    async def show(self, interaction: discord.Interaction, member: discord.Member | None = None) -> None:
        lang, member = await self.bot.db.get_language(interaction.guild_id), member or interaction.user
        row = await self.count(interaction.guild_id, member.id)
        await self.reply(interaction, TEXT(lang, "show", name=member.mention, real=row["real"]) + "\n-# " + TEXT(lang, "parts", total=row["total"], gone=row["gone"], fake=row["fake"]))

    @invites.command(name="leaderboard", description="Who invited the most members?")
    async def leaderboard(self, interaction: discord.Interaction) -> None:
        lang = await self.bot.db.get_language(interaction.guild_id)
        rows = [r for r in await self.bot.db.invite_counts(interaction.guild_id, limit=15) if r["total"]]
        lines = [f"**{i}.** <@{r['inviter_id']}> · **{r['real']}** ({r['total']} / -{r['gone']})" for i, r in enumerate(rows, 1)]
        await self.reply(interaction, embed=discord.Embed(title=TEXT(lang, "board"), description="\n".join(lines) or TEXT(lang, "empty"), color=0x8B7CFF))

    @invites.command(name="info", description="Who invited this member?")
    @app_commands.describe(member="Which member?")
    async def info(self, interaction: discord.Interaction, member: discord.Member) -> None:
        lang, row = await self.bot.db.get_language(interaction.guild_id), await self.bot.db.get_invite_join(interaction.guild_id, member.id)
        await self.reply(interaction, TEXT(lang, "info", who=member.mention, when=f"<t:{row['at']}:f>", inviter=f"<@{row['inviter_id']}>" if row["inviter_id"] else TEXT(lang, "nobody"), code=row["code"] or "-") if row
                         else TEXT(lang, "noinfo", who=member.mention))

    async def manager(self, interaction: discord.Interaction) -> str | None:
        lang = await self.bot.db.get_language(interaction.guild_id)
        if interaction.user.guild_permissions.manage_guild:
            return lang
        await self.reply(interaction, "❌ " + TEXT(lang, "manage"), hidden=True)
        return None

    @invites.command(name="setup", description="Turn the invite logger on or off (Manage Server).")
    @app_commands.describe(channel="Where should joins be posted?", enabled="On or off")
    async def setup_command(self, interaction: discord.Interaction, channel: discord.TextChannel, enabled: bool = True) -> None:
        lang = await self.manager(interaction)
        if lang is None:
            return
        if enabled and not interaction.guild.me.guild_permissions.manage_guild:
            await self.reply(interaction, "❌ " + TEXT(lang, "need"), hidden=True)
            return
        await self.bot.db.update_extras(interaction.guild_id, invites_enabled=int(enabled), invites_channel_id=channel.id)
        await self.reply(interaction, TEXT(lang, "set", channel=channel.mention) if enabled else TEXT(lang, "off"), hidden=True)

    @invites.command(name="reset", description="Reset the invites of a member or of everybody (Manage Server).")
    @app_commands.describe(member="Only this member (empty = everybody)")
    async def reset(self, interaction: discord.Interaction, member: discord.Member | None = None) -> None:
        lang = await self.manager(interaction)
        if lang is not None:
            await self.bot.db.reset_invites(interaction.guild_id, member.id if member else None)
            await self.reply(interaction, TEXT(lang, "reset"), hidden=True)


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(InvitesCog(bot))
