"""
Csapda csatorna (honeypot) - aki ide ír, azt a bot kérdés nélkül kirúgja.

A feltört / spam bot fiókok jellemzően minden látható csatornába beírnak (ingyen Nitro, kriptó, „nézd meg ezt”).
Egy jól látható, „ide ne írj” csatorna ezért kiszűri őket: ember nem ír ide, a bot fiók igen.

* Művelet: kirúgás, **softban** (kirúgás + az utolsó X óra üzeneteinek törlése az egész szerveren - spam fiókoknál
  ez a legjobb, mert a többi csatornába küldött spamet is eltünteti), vagy végleges kitiltás.
* Soha nem bántja: a botokat és webhookokat, a szerver tulajdonosát, az adminokat, az Üzenetek kezelése /
  Szerver kezelése joggal rendelkezőket, a kivételezett rangokat, és akit a bot rangja miatt úgysem tudna.
* Az üzenetet mindig törli, a tagnak (ha be van kapcsolva) DM-ben megírja, miért repült, moderációs esetet
  nyit és a log csatornába is ír (AutoMod esemény).
* Bekapcsoláskor (ha kéri) kitesz a csatornába egy figyelmeztetést, hogy ember véletlenül se írjon oda.
* Beállítás: /honeypot.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

import discord
from discord.ext import commands

from bot.core.bot import CommunityBot

logger = logging.getLogger("bot.honeypot")

COG_NAME = "Csapda csatorna"
ACTIONS = ("kick", "softban", "ban")
HANDLED_TTL = 120          # s - a spam fiók 10 üzenetet is küld egyszerre: csak egyszer lépünk
CONFIG_TTL = 30            # s


def _t(lang: str, hu: str, en: str) -> str:
    return hu if lang == "hu" else en


def warning_embed(lang: str, action: str) -> discord.Embed:
    what = {"kick": _t(lang, "kirúgja", "kicks"), "softban": _t(lang, "kirúgja és törli az üzeneteit", "kicks and deletes the messages of"),
            "ban": _t(lang, "kitiltja", "bans")}.get(action, _t(lang, "kirúgja", "kicks"))
    embed = discord.Embed(
        title=_t(lang, "⛔ Ebbe a csatornába ne írj!", "⛔ Do not write in this channel!"),
        description=_t(
            lang,
            f"Ez egy **csapda a spam és feltört fiókok ellen**. Aki ide üzenetet küld, azt a bot automatikusan "
            f"{what}.\n\nHa véletlenül mégis ide írtál, egyszerűen lépj be újra a szerverre.",
            f"This is a **trap for spam and hacked accounts**. The bot automatically {what} anyone who posts here."
            "\n\nIf this happened to you by mistake, simply rejoin the server."),
        color=0xEF4444)
    embed.set_footer(text="Vantiq • honeypot")
    return embed


class HoneypotCog(commands.Cog, name=COG_NAME):
    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot
        self._config: dict[int, tuple[float, dict[str, Any]]] = {}
        self._handled: dict[tuple[int, int], float] = {}

    # ---------------------------------------------------------------- config
    async def config(self, guild_id: int) -> dict[str, Any]:
        hit = self._config.get(guild_id)
        if hit and time.monotonic() - hit[0] < CONFIG_TTL:
            return hit[1]
        cfg = await self.bot.db.get_honeypot_settings(guild_id)
        self._config[guild_id] = (time.monotonic(), cfg)
        return cfg

    def invalidate(self, guild_id: int) -> None:
        self._config.pop(guild_id, None)

    @staticmethod
    def ignored_roles(cfg: dict[str, Any]) -> set[int]:
        try:
            return {int(x) for x in json.loads(cfg.get("ignored_roles") or "[]")}
        except (TypeError, ValueError):
            return set()

    # ---------------------------------------------------------------- who is safe
    def exempt(self, member: discord.Member, cfg: dict[str, Any]) -> str | None:
        """Why this member must not be touched (None = act)."""
        if member.bot:
            return "bot"
        guild = member.guild
        if member.id == guild.owner_id:
            return "owner"
        perms = member.guild_permissions
        if perms.administrator or perms.manage_guild or perms.manage_messages or perms.kick_members:
            return "staff"
        if self.ignored_roles(cfg) & {r.id for r in member.roles}:
            return "ignored_role"
        me = guild.me
        if me is not None and member.top_role >= me.top_role:
            return "hierarchy"
        return None

    def problems(self, guild: discord.Guild, cfg: dict[str, Any]) -> list[str]:
        out = []
        me = guild.me
        if not me:
            return out
        action = cfg.get("action") or "softban"
        if action == "kick" and not me.guild_permissions.kick_members:
            out.append("A botnak nincs Tagok kirúgása joga.")
        if action in ("softban", "ban") and not me.guild_permissions.ban_members:
            out.append("A botnak nincs Tagok kitiltása joga.")
        ch = guild.get_channel(cfg.get("channel_id") or 0)
        if cfg.get("enabled") and not isinstance(ch, discord.TextChannel):
            out.append("A csapda csatorna nem található - válassz újat.")
        elif isinstance(ch, discord.TextChannel):
            p = ch.permissions_for(me)
            if not (p.view_channel and p.manage_messages):
                out.append(f"A botnak nincs Üzenetek kezelése joga itt: #{ch.name}")
        return out

    # ---------------------------------------------------------------- the trap
    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        guild = message.guild
        if guild is None or message.webhook_id or getattr(message.author, "bot", False):
            return
        cfg = await self.config(guild.id)
        if not cfg.get("enabled") or not cfg.get("channel_id") or message.channel.id != int(cfg["channel_id"]):
            return
        member = message.author if isinstance(message.author, discord.Member) else guild.get_member(message.author.id)
        if member is None:
            return
        reason = self.exempt(member, cfg)
        if reason:
            logger.debug("Csapda csatorna: %s kivétel (%s)", member.id, reason)
            return
        try:
            await message.delete()
        except discord.HTTPException:
            pass
        key = (guild.id, member.id)
        now = time.monotonic()
        self._handled = {k: v for k, v in self._handled.items() if now - v < HANDLED_TTL}
        if key in self._handled:  # the same spam burst: the action is already on its way
            return
        self._handled[key] = now
        await self.punish(member, cfg, message)

    async def punish(self, member: discord.Member, cfg: dict[str, Any], message: discord.Message | None) -> bool:
        guild = member.guild
        lang = await self.bot.db.get_language(guild.id)
        action = cfg.get("action") if cfg.get("action") in ACTIONS else "softban"
        hours = max(0, min(168, int(cfg.get("delete_hours") or 0)))
        reason = _t(lang, "Honeypot: üzenet a tiltott csatornában (valószínűleg spam / feltört fiók)",
                    "Honeypot: posted in the trap channel (likely spam / hacked account)")
        if cfg.get("notify_user"):
            try:  # before the kick - afterwards we share no server with them and the DM fails
                await member.send(_t(
                    lang,
                    f"A(z) **{guild.name}** szerverről automatikusan eltávolítottunk, mert a csapda csatornába írtál. "
                    "Ezt a spam és feltört fiókok kiszűrésére használjuk. Ha nem te voltál, **változtasd meg a "
                    "jelszavad**; ha véletlen volt, nyugodtan lépj be újra.",
                    f"You were removed from **{guild.name}** automatically because you posted in the trap channel, "
                    "which is used to catch spam and hacked accounts. If it wasn't you, **change your password**; "
                    "if it was a mistake, feel free to rejoin."))
            except discord.HTTPException:
                pass
        try:
            if action == "kick":
                await member.kick(reason=reason)
            elif action == "softban":
                await guild.ban(member, reason=reason, delete_message_seconds=hours * 3600)
                await guild.unban(member, reason=_t(lang, "Honeypot: softban vége", "Honeypot: softban done"))
            else:
                await guild.ban(member, reason=reason, delete_message_seconds=hours * 3600)
        except discord.HTTPException as exc:
            logger.warning("Csapda csatorna: %s nem sikerült (guild=%d, user=%d): %s", action, guild.id, member.id, exc)
            return False
        logger.info("Csapda csatorna: %s (guild=%d, user=%d)", action, guild.id, member.id)
        await self.bot.db.bump_honeypot_caught(guild.id)
        self.invalidate(guild.id)
        label = {"kick": "Kick", "softban": "Softban", "ban": "Ban"}[action]
        try:
            case_id = await self.bot.db.create_mod_case(guild_id=guild.id, user_id=member.id,
                                                        moderator_id=self.bot.user.id if self.bot.user else 0,
                                                        action=f"{label} (Csapda)", reason=reason)
        except Exception:  # pragma: no cover - the kick already happened
            logger.exception("Csapda csatorna: moderációs eset mentése sikertelen")
            case_id = None
        await self.log(guild, member, label, case_id, message, lang)
        return True

    async def log(self, guild: discord.Guild, member: discord.Member, label: str, case_id: int | None,
                  message: discord.Message | None, lang: str) -> None:
        try:
            from bot.cogs.logging import log_destination
            dest = await log_destination(self.bot, guild, "automod_action")
        except Exception:
            dest = None
        if dest is None:
            return
        embed = discord.Embed(title=_t(lang, f"🪤 Honeypot - {label}", f"🪤 Honeypot - {label}"), color=0xEF4444)
        embed.add_field(name=_t(lang, "Tag", "Member"), value=f"{member} (`{member.id}`)", inline=False)
        if member.joined_at:
            embed.add_field(name=_t(lang, "Csatlakozott", "Joined"), value=f"<t:{int(member.joined_at.timestamp())}:R>")
        embed.add_field(name=_t(lang, "Fiók létrehozva", "Account created"), value=f"<t:{int(member.created_at.timestamp())}:R>")
        if message is not None:
            text = (message.content or "").strip() or _t(lang, "(nincs szöveg - kép vagy fájl)", "(no text - image or file)")
            embed.add_field(name=_t(lang, "Üzenet", "Message"), value=text[:1000], inline=False)
        if case_id:
            embed.set_footer(text=f"Case #{case_id}")
        embed.set_thumbnail(url=member.display_avatar.url)
        try:
            await dest.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            pass

    # ---------------------------------------------------------------- setup hook
    async def after_save(self, guild: discord.Guild) -> None:
        """Called by the setup command: refresh the cache and post / move the warning message."""
        self.invalidate(guild.id)
        cfg = await self.config(guild.id)
        channel = guild.get_channel(cfg.get("channel_id") or 0)
        old_ch = guild.get_channel(cfg.get("warning_channel_id") or 0)
        lang = await self.bot.db.get_language(guild.id)
        wanted = bool(cfg.get("enabled") and cfg.get("post_warning") and isinstance(channel, discord.TextChannel))
        old_msg = None
        if isinstance(old_ch, discord.TextChannel) and cfg.get("warning_message_id"):
            try:
                old_msg = await old_ch.fetch_message(int(cfg["warning_message_id"]))
            except discord.HTTPException:
                old_msg = None
        if old_msg is not None and (not wanted or old_ch.id != channel.id):
            try:
                await old_msg.delete()
            except discord.HTTPException:
                pass
            old_msg = None
        if not wanted:
            await self.bot.db.update_honeypot_settings(guild.id, warning_channel_id=None, warning_message_id=None)
            self.invalidate(guild.id)
            return
        embed = warning_embed(lang, cfg.get("action") or "softban")
        try:
            if old_msg is not None:
                await old_msg.edit(embed=embed)
                return
            msg = await channel.send(embed=embed)
        except discord.HTTPException as exc:
            logger.warning("Csapda csatorna figyelmeztetés nem küldhető (guild=%d): %s", guild.id, exc)
            return
        await self.bot.db.update_honeypot_settings(guild.id, warning_channel_id=channel.id, warning_message_id=msg.id)
        self.invalidate(guild.id)


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(HoneypotCog(bot))
