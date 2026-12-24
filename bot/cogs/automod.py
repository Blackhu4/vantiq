"""
Advanced AutoMod and Anti-Raid system.
Spam, repeated text, invites, scam and advertising links, ready-made word lists, mass mentions, and raids.
Provides granular whitelisting and gentle, non-destructive mitigations.
"""

from __future__ import annotations

import asyncio
import collections
import datetime
import json
import logging
import time

import discord
from discord import app_commands
from discord.ext import commands

from bot.core.bot import CommunityBot
from bot.core.utils import error_embed, success_embed, warning_embed
from bot.core.log_texts import automod_log
from bot.core.reply_language import literal, translate, translate_embed
from bot.services import extras, word_filter as wf
from config import Config

logger = logging.getLogger("bot.automod")

TEMPLATE_NAMES = {"profanity": "Káromkodás", "hate": "Gyűlöletbeszéd", "sexual": "Szexuális tartalom", "scam": "Átverés", "ads": "Reklám"}
LINK_NAMES = {"blocked": "Tiltott weboldal", "fake": "Hamis weboldal", "masked": "Elrejtett link", "logger": "IP-naplózó link",
              "short": "Rövidített link", "bait": "Gyanús Adathalász Link"}
ACTIONS = {"delete": "Üzenet törölve", "warn": "Figyelmeztetés", "timeout": "Némítás"}
RAID_ACTIONS = ("timeout", "kick", "ban")
ACTION_NAMES = {"alert": "Csak értesítés", "timeout": "Némítás", "kick": "Kirúgás", "ban": "Kitiltás"}


class AutoModCog(commands.Cog, name="AutoMod"):
    """Automatikus moderációs és Anti-Raid védelmi mechanizmusok."""

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot

        # In-memory sliding windows for rate limiting and spam tracking
        # guild_id -> user_id -> list of message timestamps
        self.user_message_times: dict[int, dict[int, list[float]]] = collections.defaultdict(
            lambda: collections.defaultdict(list)
        )
        # guild_id -> user_id -> last_message_content
        self.user_last_content: dict[int, dict[int, str]] = collections.defaultdict(dict)

        # Anti-Raid: guild_id -> recent joins (time, member id); guild_id -> when raid mode ends
        self.guild_joins: dict[int, list[tuple[float, int]]] = collections.defaultdict(list)
        self.raid_until: dict[int, float] = {}
        self._raid_before: dict[int, dict] = {}   # what to restore when raid mode ends
        self._swept = 0.0
        self._tasks: set[asyncio.Task] = set()

    def _is_whitelisted(
        self,
        member: discord.Member,
        channel: discord.abc.GuildChannel,
        config: dict,
    ) -> bool:
        """Check if user or channel is whitelisted from AutoMod rules."""
        if member.bot or member.guild_permissions.administrator:
            return True

        whitelist_roles: list[int] = json.loads(config.get("whitelist_roles") or "[]")
        whitelist_channels: list[int] = json.loads(config.get("whitelist_channels") or "[]")

        if channel.id in whitelist_channels:
            return True

        for role in member.roles:
            if role.id in whitelist_roles:
                return True

        return False

    async def _execute_automod_action(
        self,
        message: discord.Message,
        rule_name: str,
        config: dict,
    ) -> None:
        """Trigger configured AutoMod punishment: delete, warn, or timeout."""
        action = config.get("action", "delete")
        user = message.author
        if not isinstance(user, discord.Member):
            return
        lang = await self.bot.db.get_language(message.guild.id)
        rule_name = translate(rule_name, lang, True)

        # Always delete the offending message
        try:
            await message.delete()
        except Exception:
            pass

        # Send alert to user
        try:
            if not config.get("notify", 1):
                raise ValueError("notice switched off")
            notice = warning_embed(
                "AutoMod Figyelmeztetés",
                f"A(z) **{message.guild.name}** szerveren töröltük az üzenetedet a következő szabály megsértése miatt: **{rule_name}**.",
            )
            with literal():   # a private message has no server, so its language is set here
                await user.send(embed=translate_embed(notice, lang))
        except Exception:
            pass

        # Apply escalation if configured
        if action == "timeout":
            seconds = config.get("timeout_duration", 300)
            until = discord.utils.utcnow() + datetime.timedelta(seconds=seconds)
            try:
                await user.timeout(until, reason=f"AutoMod: {rule_name}")
            except Exception:
                pass
        elif action == "warn":
            case_id = await self.bot.db.create_mod_case(
                guild_id=message.guild.id,
                user_id=user.id,
                moderator_id=self.bot.user.id,
                action="Warn (AutoMod)",
                reason=f"AutoMod: {rule_name}",
            )
            await self.bot.db.add_warning(
                guild_id=message.guild.id,
                case_id=case_id,
                user_id=user.id,
                moderator_id=self.bot.user.id,
                reason=f"AutoMod: {rule_name}",
                timestamp=int(time.time()),
            )

        # Notify log channel
        from bot.cogs.logging import log_destination

        chan = await log_destination(self.bot, message.guild, "automod_action")
        if chan is not None:
            log_embed = warning_embed(f"🛡️ AutoMod | {rule_name}", automod_log(lang, [
                ("Tag", f"{user.mention} (`{user.id}`)"), ("Csatorna", message.channel.mention),
                ("Művelet", ACTIONS.get(action, action)), ("Tartalom", f"`{message.content[:200]}`")]))
            try:
                with literal():   # the deleted text must stay as it was written
                    await chan.send(embed=log_embed)
            except Exception:
                pass

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        """Scan messages for AutoMod rule violations."""
        await self._scan(message, edited=False)

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message) -> None:
        """Editing a harmless message into an advert must not get around the filters."""
        if before.content != after.content:
            await self._scan(after, edited=True)

    async def _scan(self, message: discord.Message, edited: bool) -> None:
        if not message.guild or message.author.bot or not isinstance(message.author, discord.Member):
            return
        cfg = await self.bot.db.get_automod_config(message.guild.id)
        if not cfg.get("enabled") or self._is_whitelisted(message.author, message.channel, cfg):  # type: ignore[arg-type]
            return
        more = await extras.load(self.bot.db, message.guild.id)
        if edited and not more["automod_edits"]:
            return
        cfg["notify"] = more["automod_notify"]
        rule = None if edited else self._flood_rule(message, cfg, more)
        rule = rule or self.content_rule(message.content, len(message.mentions), cfg, more)
        if rule:
            await self._execute_automod_action(message, rule, cfg)

    def _flood_rule(self, message: discord.Message, cfg: dict, more: dict) -> str | None:
        """Rules that depend on the member's earlier messages."""
        guild_id, user_id, now = message.guild.id, message.author.id, time.time()  # type: ignore[union-attr]
        self._sweep(now)
        if cfg.get("anti_spam"):
            window = int(more["automod_spam_seconds"])
            times = [t for t in self.user_message_times[guild_id][user_id] if now - t < window] + [now]
            self.user_message_times[guild_id][user_id] = times
            if len(times) > int(more["automod_spam_count"]):
                return "Gyors Üzenet Spam"
        content = message.content.strip().lower()
        if cfg.get("anti_repeated") and len(content) > 5:
            last = self.user_last_content[guild_id].get(user_id, "")
            self.user_last_content[guild_id][user_id] = content
            if content == last:
                return "Ismételt Üzenet Spam"
        return None

    def _sweep(self, now: float) -> None:
        """Forget members who haven't written for a while, so the bot's memory doesn't grow forever."""
        if now - self._swept < 600:
            return
        self._swept = now
        for guild_id, users in list(self.user_message_times.items()):
            for user_id in [u for u, times in users.items() if not times or now - times[-1] > 600]:
                del users[user_id]
                self.user_last_content[guild_id].pop(user_id, None)

    @staticmethod
    def content_rule(content: str, mentions: int, cfg: dict, more: dict) -> str | None:
        """The first rule this text breaks, or None. No Discord calls."""
        allowed = extras.words(more["automod_allowed_domains"])
        if cfg.get("anti_mentions") and mentions > (limit := cfg.get("mention_limit", 5)):
            return f"Túl Sok Említés (>{limit})"
        if cfg.get("anti_scam"):
            found = wf.scam_link(content, blocked=extras.words(more["automod_blocked_domains"]), allowed=allowed,
                                 shorteners=bool(more["automod_shorteners"]), masked=bool(more["automod_masked_links"]))
            if found:
                return LINK_NAMES[found]
        elif any(wf.in_domains(wf.host(u), extras.words(more["automod_blocked_domains"])) for u in wf.urls(content)):
            return LINK_NAMES["blocked"]
        if cfg.get("anti_invites") and wf.has_invite(content):
            return "Discord Meghívó Link"
        if more["automod_ads"] and wf.is_advert(content, allowed):
            return "Reklám"
        if cfg.get("anti_links") and wf.has_link(content, allowed):
            return "Link"
        listed = wf.match_templates(content, extras.words(more["automod_templates"]), extras.words(more["automod_languages"]))
        if listed:
            return TEMPLATE_NAMES[listed]
        if wf.match_words(content, extras.words(cfg.get("blocked_words")), whole=more["automod_match"] == "word"):
            return "Tiltott Szó Használata"
        if cfg.get("anti_caps") and len(content) > 12:
            limit = cfg.get("caps_limit", 70)
            letters = [c for c in content if c.isalpha()]
            if letters and sum(c.isupper() for c in letters) / len(letters) * 100 >= limit:
                return f"Túlzott Nagybetűs Írás (>{limit}%)"
        if cfg.get("anti_emojis") and wf.count_emojis(content) > (limit := cfg.get("emoji_limit", 10)):
            return f"Túl Sok Emoji (>{limit})"
        if more["automod_zalgo"] and wf.zalgo(content):
            return "Torzított szöveg"
        return None

    # =========================================================================
    # ANTI-RAID
    # =========================================================================

    @staticmethod
    def suspicious(member: discord.Member, cfg: dict, now: datetime.datetime | None = None) -> str | None:
        """Why a single new account looks suspicious, or None."""
        now = now or discord.utils.utcnow()
        if member.bot:
            return "Nem ellenőrzött bot" if cfg["raid_unverified_bots"] and not member.public_flags.verified_bot else None
        days = int(cfg["raid_min_age_days"])
        if days and now - member.created_at < datetime.timedelta(days=days):
            return "Túl új fiók"
        if cfg["raid_no_avatar"] and member.avatar is None:
            return "Nincs profilkép"
        names = " ".join(filter(None, (member.name, member.global_name)))
        if wf.match_words(names, extras.words(cfg["raid_names"])):
            return "Tiltott név"
        return None

    async def _punish(self, member: discord.Member, action: str, reason: str) -> bool:
        if action not in RAID_ACTIONS or member.id == member.guild.owner_id:
            return False
        try:
            if action == "timeout":
                await member.timeout(discord.utils.utcnow() + datetime.timedelta(days=1), reason=reason)
            elif action == "kick":
                await member.kick(reason=reason)
            else:
                await member.ban(reason=reason, delete_message_seconds=3600)
            return True
        except discord.HTTPException as exc:
            logger.warning("Anti-Raid: %s sikertelen (guild=%d, user=%d): %s", action, member.guild.id, member.id, exc)
            return False

    async def _raid_alert(self, guild: discord.Guild, cfg: dict, embed: discord.Embed, ping: bool = False) -> None:
        from bot.cogs.logging import log_destination

        channel = guild.get_channel(int(cfg["raid_channel_id"])) if cfg["raid_channel_id"] else None
        channel = channel or await log_destination(self.bot, guild, "antiraid_alert")
        if channel is None:
            return
        role = guild.get_role(int(cfg["raid_role_id"])) if cfg["raid_role_id"] else None
        content = (role.mention if role else "@here") if ping else None
        try:
            await channel.send(content=content, embed=embed, allowed_mentions=discord.AllowedMentions(everyone=True, roles=True, users=False))
        except discord.HTTPException:
            logger.warning("Anti-Raid riasztás nem küldhető (guild=%d)", guild.id)

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        """Check the new account, then watch for join floods."""
        guild = member.guild
        settings = await self.bot.db.get_guild_settings(guild.id)
        if not settings.get("antiraid_enabled"):
            return
        cfg = await extras.load(self.bot.db, guild.id)
        why = self.suspicious(member, cfg)
        if why:
            action = "kick" if member.bot else cfg["raid_join_action"]
            done = await self._punish(member, action, f"Anti-Raid: {why}")
            await self._raid_alert(guild, cfg, warning_embed(
                "🛡️ Gyanús fiók csatlakozott", automod_log(await self.bot.db.get_language(guild.id), [
                    ("Tag", f"{member.mention} (`{member.id}`)"), ("Ok", why), ("Fiók létrehozva", discord.utils.format_dt(member.created_at, "R")),
                    ("Művelet", ACTION_NAMES.get(action, action) if done else ACTION_NAMES["alert"])])))
            if done and action in ("kick", "ban"):
                return
        if member.bot:
            return
        now, window = time.time(), int(cfg["raid_window"])
        joins = [j for j in self.guild_joins[guild.id] if now - j[0] < window] + [(now, member.id)]
        self.guild_joins[guild.id] = joins
        if now < self.raid_until.get(guild.id, 0):   # raid mode: everyone who joins now gets the same answer
            self.raid_until[guild.id] = max(self.raid_until[guild.id], now + 60)
            await self._punish(member, cfg["raid_action"], "Anti-Raid: raid közben csatlakozott")
            return
        limit = int(settings.get("antiraid_join_limit") or 5)
        if len(joins) >= limit:
            await self.start_raid_mode(guild, cfg, joined=[uid for _, uid in joins], limit=limit)

    async def start_raid_mode(self, guild: discord.Guild, cfg: dict, joined: list[int], limit: int = 0) -> None:
        """Alert, raise the walls, deal with the accounts of this wave, and clean up by itself later."""
        minutes = int(cfg["raid_minutes"])
        self.raid_until[guild.id] = time.time() + minutes * 60
        steps, changes = [], {}
        if cfg["raid_verification"] and guild.verification_level < discord.VerificationLevel.highest:
            self._raid_before.setdefault(guild.id, {})["verification_level"] = guild.verification_level
            changes["verification_level"] = discord.VerificationLevel.highest
            steps.append("A belépés ellenőrzése a legmagasabb szintre állt.")
        if cfg["raid_pause_invites"]:
            changes["invites_disabled_until"] = discord.utils.utcnow() + datetime.timedelta(minutes=minutes)
            steps.append("A meghívók szünetelnek.")
        if changes:
            try:
                await guild.edit(**changes, reason="Anti-Raid")
            except (discord.HTTPException, TypeError) as exc:
                logger.warning("Anti-Raid: a szerver zárolása sikertelen (guild=%d): %s", guild.id, exc)
                self._raid_before.pop(guild.id, None)
                steps = ["⚠️ A szerver zárolása nem sikerült: hiányzik a Szerver kezelése jog."]
        hit = 0
        for uid in joined:
            member = guild.get_member(uid)
            if member is not None and await self._punish(member, cfg["raid_action"], "Anti-Raid: raid közben csatlakozott"):
                hit += 1
        if hit:
            lang = await self.bot.db.get_language(guild.id)
            steps.append(f"{translate(ACTION_NAMES[cfg['raid_action']], lang, True)}: **{hit}**")
        await self._raid_alert(guild, cfg, error_embed(
            "🚨 LEHETSÉGES RAID ÉSZLELVE!",
            f"**{len(joined)}** új tag csatlakozott **{int(cfg['raid_window'])}** másodperc alatt.\n"
            + "\n".join(steps) + f"\nA védelem {minutes} perc múlva magától kikapcsol."), ping=True)
        if minutes:
            task = asyncio.create_task(self._end_raid_later(guild.id, minutes * 60))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def _end_raid_later(self, guild_id: int, seconds: float) -> None:
        await asyncio.sleep(seconds)
        while (left := self.raid_until.get(guild_id, 0) - time.time()) > 0:   # extended while accounts keep coming
            await asyncio.sleep(left)
        self.raid_until.pop(guild_id, None)
        before, guild = self._raid_before.pop(guild_id, None), self.bot.get_guild(guild_id)
        if before and guild is not None:
            try:
                await guild.edit(**before, reason="Anti-Raid: vége")
            except discord.HTTPException as exc:
                logger.warning("Anti-Raid: a visszaállítás sikertelen (guild=%d): %s", guild_id, exc)

    # =========================================================================
    # SLASH COMMANDS FOR AUTOMOD & ANTI-RAID
    # =========================================================================

    automod_group = app_commands.Group(
        name="automod",
        description="AutoMod védelmi szabályok beállítása",
        default_permissions=discord.Permissions(administrator=True),
    )

    @automod_group.command(name="toggle", description="AutoMod be- vagy kikapcsolása.")
    @app_commands.describe(enabled="Engedélyezve vagy letiltva")
    async def automod_toggle(self, interaction: discord.Interaction, enabled: bool) -> None:
        if not interaction.guild:
            return
        await self.bot.db.update_automod_config(interaction.guild.id, enabled=1 if enabled else 0)
        status = "bekapcsolva ✅" if enabled else "kikapcsolva ❌"
        await interaction.response.send_message(
            embed=success_embed("AutoMod Módosítva", f"Az AutoMod mostantól **{status}** ezen a szerveren.")
        )

    @automod_group.command(name="action", description="AutoMod büntetési intézkedés beállítása.")
    @app_commands.describe(action="Alkalmazandó művelet szabályszegéskor")
    @app_commands.choices(
        action=[
            app_commands.Choice(name="Üzenet Törlése (Delete)", value="delete"),
            app_commands.Choice(name="Figyelmeztetés (Warn)", value="warn"),
            app_commands.Choice(name="Némítás (Timeout)", value="timeout"),
        ]
    )
    async def automod_action(
        self, interaction: discord.Interaction, action: app_commands.Choice[str]
    ) -> None:
        if not interaction.guild:
            return
        await self.bot.db.update_automod_config(interaction.guild.id, action=action.value)
        await interaction.response.send_message(
            embed=success_embed("Művelet Beállítva", f"Az AutoMod büntetési művelete: `{action.name}`.")
        )

    @automod_group.command(name="addword", description="Tiltott szó hozzáadása a feketelistához.")
    @app_commands.describe(word="A blokkolandó kifejezés")
    async def add_blocked_word(self, interaction: discord.Interaction, word: str) -> None:
        if not interaction.guild:
            return
        cfg = await self.bot.db.get_automod_config(interaction.guild.id)
        words: list[str] = json.loads(cfg.get("blocked_words") or "[]")
        cleaned = word.strip().lower()
        if cleaned in words:
            await interaction.response.send_message("Ez a szó már szerepel a tiltólistán!", ephemeral=True)
            return

        limit = Config.MAX_BLOCKED_WORDS
        if len(words) >= limit:
            await interaction.response.send_message(f"❌ Elérted a tiltólista limitjét ({limit} szó).", ephemeral=True)
            return

        words.append(cleaned)
        await self.bot.db.update_automod_config(interaction.guild.id, blocked_words=json.dumps(words))
        await interaction.response.send_message(
            embed=success_embed("Szó Hozzáadva", f"A(z) `{cleaned}` kifejezés sikeresen felkerült a tiltólistára.")
        )

    antiraid_group = app_commands.Group(
        name="antiraid",
        description="Anti-Raid biztonsági rendszer",
        default_permissions=discord.Permissions(administrator=True),
    )

    @antiraid_group.command(name="emergency", description="Szerver vészhelyzeti zárolásának kézi be/kikapcsolása.")
    @app_commands.describe(enable="Vészhelyzeti mód aktiválása")
    async def antiraid_emergency(self, interaction: discord.Interaction, enable: bool) -> None:
        guild = interaction.guild
        if not guild:
            return

        await interaction.response.defer()
        # Non-destructive: Adjust verification level or slowmode
        if enable:
            self._raid_before.setdefault(guild.id, {"verification_level": guild.verification_level})
            await guild.edit(verification_level=discord.VerificationLevel.high)
            await interaction.followup.send(
                embed=warning_embed(
                    "🚨 Vészhelyzeti Mód Aktiválva",
                    "A szerver ellenőrzési szintje magasra (High) lett állítva a raid megakadályozására.",
                )
            )
        else:
            self.raid_until.pop(guild.id, None)
            before = self._raid_before.pop(guild.id, {"verification_level": discord.VerificationLevel.medium})
            await guild.edit(**before, invites_disabled_until=None)
            await interaction.followup.send(
                embed=success_embed(
                    "✅ Vészhelyzeti Mód Feloldva",
                    "A szerver ellenőrzési szintje visszaállt a normál szintre.",
                )
            )


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(AutoModCog(bot))
