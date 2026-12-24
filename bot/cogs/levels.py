"""
Leveling and XP progression system with anti-spam cooldown, rank cards,
leaderboard rankings, and automated role rewards.
"""

from __future__ import annotations

import io
import asyncio
import logging
import math
import random
import time
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from bot.core.bot import CommunityBot
from bot.core.features import FeatureStates, running
from config import Config
from bot.core.utils import create_embed, success_embed
from bot.core.reply_language import literal, translate_embed
from bot.services import cards, extras, leveling
from bot.services.leveling import xp_for_level
from bot.services.verification import POWERFUL

logger = logging.getLogger("bot.levels")


REWARD_TEXT = {
    "saved": ("✅ Level {level} gives {role}.", "✅ A(z) {level}. szintért ez jár: {role}.", "✅ Level {level} gibt {role}.", "✅ レベル {level} で {role} を付与します。"),
    "removed": ("✅ Level {level} has no reward now.", "✅ A(z) {level}. szintért már nem jár rang.", "✅ Level {level} hat keine Belohnung mehr.", "✅ レベル {level} の報酬を削除しました。"),
    "role": ("❌ I can't give this role: it has moderator permissions, or it is above my own role.", "❌ Ezt a rangot nem adhatom: moderátori joga van, vagy a bot rangja fölött van.", "❌ Diese Rolle kann ich nicht geben: Sie hat Moderatorenrechte oder steht über meiner Rolle.", "❌ このロールは付与できません。モデレーター権限があるか、ボットのロールより上にあります。"),
    "limit": ("❌ A server can have {n} level rewards.", "❌ Egy szervernek {n} szintjutalma lehet.", "❌ Ein Server kann {n} Level-Belohnungen haben.", "❌ レベル報酬は {n} 個までです。"),
}
RANK_WORDS = {"en": ("Level", "Rank", "XP"), "hu": ("Szint", "Helyezés", "XP"), "de": ("Level", "Platz", "XP"), "ja": ("レベル", "順位", "XP")}


class LevelsCog(commands.Cog, name="Szintrendszer"):
    """XP gyűjtés, ranglétra és szintjutalmak."""

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot
        self._lock = asyncio.Lock()   # messages and voice both rewrite a member's row

    async def cog_load(self) -> None:
        self.voice_tick.start()

    def cog_unload(self) -> None:
        self.voice_tick.cancel()

    @tasks.loop(minutes=1)
    async def voice_tick(self) -> None:
        """Once a minute: XP for everyone who is in voice with company."""
        if not running(self.bot, "levels"):
            return
        states = getattr(self.bot, "features", None)
        for guild in self.bot.guilds:
            if isinstance(states, FeatureStates) and states.place(guild):
                continue   # maintenance of the bot or of this shard
            try:
                await self._voice_guild(guild)
            except Exception:
                logger.exception("Voice XP failed (guild=%s)", guild.id)

    @voice_tick.before_loop
    async def _before_voice_tick(self) -> None:
        await self.bot.wait_until_ready()

    async def _voice_guild(self, guild: discord.Guild) -> None:
        rules = await leveling.rules(self.bot.db, guild.id)
        if rules["voice_xp"] <= 0:
            return
        settings = await self.bot.db.get_guild_settings(guild.id)
        if not settings.get("levels_enabled", 1):
            return
        amount = rules["voice_xp"]
        for channel in [*guild.voice_channels, *guild.stage_channels]:
            if guild.afk_channel and channel.id == guild.afk_channel.id:
                continue
            people = [m for m in channel.members
                      if not m.bot and m.voice and not (m.voice.self_deaf or m.voice.deaf)]
            if len(people) < 2:
                continue   # sitting alone earns nothing
            for member in people:
                async with self._lock:
                    old, new = await self._grant(guild.id, member.id, amount, rules)
                if new > old:
                    await self._handle_level_up(member, channel, new, old)

    async def _grant(self, guild_id: int, user_id: int, amount: int, rules: dict[str, int],
                     message_ts: float | None = None) -> tuple[int, int]:
        """Add XP and level up. Returns (old level, new level). Call with the lock held."""
        row = await self.bot.db.fetch_one(
            "SELECT * FROM levels WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
        xp = (row["xp"] if row else 0) + amount
        old = level = row["level"] if row else 0
        while xp >= xp_for_level(level, rules):
            xp -= xp_for_level(level, rules)
            level += 1
        # Voice XP keeps the message cooldown as it was
        ts = message_ts if message_ts is not None else (row or {}).get("last_message_ts", 0)
        await self.bot.db.execute(
            """
            INSERT INTO levels (guild_id, user_id, xp, level, last_message_ts)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(guild_id, user_id) DO UPDATE SET
                xp = excluded.xp,
                level = excluded.level,
                last_message_ts = excluded.last_message_ts
            """,
            (guild_id, user_id, xp, level, ts),
        )
        await self.bot.db.count_day(guild_id, user_id, "xp", amount)
        return old, level

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        """Award XP on non-spam messages, by the server's own rules."""
        if not message.guild or message.author.bot:
            return

        settings = await self.bot.db.get_guild_settings(message.guild.id)
        if not settings.get("levels_enabled", 1):
            return

        guild_id = message.guild.id
        user_id = message.author.id
        now = time.time()

        rules = await leveling.rules(self.bot.db, guild_id)
        gained_xp = random.randint(rules["xp_min"], max(rules["xp_min"], rules["xp_max"]))

        async with self._lock:
            user_data = await self.bot.db.fetch_one(
                "SELECT last_message_ts FROM levels WHERE guild_id = ? AND user_id = ?",
                (guild_id, user_id),
            )
            if user_data and now - (user_data.get("last_message_ts") or 0) < rules["xp_cooldown"]:
                return  # Cooldown active
            old_lvl, current_lvl = await self._grant(guild_id, user_id, gained_xp, rules, now)

        if current_lvl > old_lvl:
            await self._handle_level_up(message.author, message.channel, current_lvl, old_lvl)

    async def compose(self, member: discord.Member, level: int, cfg: dict[str, Any], lang: str) -> dict[str, Any]:
        """The finished level-up message in the server's language."""
        embed = translate_embed(create_embed(title="🎉 Szintlépés!", description=f"Gratulálunk {member.mention}! Elérted a(z) **{level}. szintet**!", color=0xF1C40F, author=member), lang)
        return await cards.build(cfg, cfg["level_format"], embed, member, member.guild, member.mention, self.bot.db, "level")

    async def _handle_level_up(self, member: discord.abc.User, source: discord.abc.Messageable,
                               new_level: int, old_level: int) -> None:
        """Notify user of level up and grant any role rewards."""
        if not isinstance(member, discord.Member):
            return
        guild = member.guild

        settings = await self.bot.db.get_guild_settings(guild.id)
        lvl_chan_id = settings.get("level_channel_id")
        target_channel = guild.get_channel(lvl_chan_id) if lvl_chan_id else source

        if isinstance(target_channel, (discord.TextChannel, discord.VoiceChannel, discord.StageChannel)):
            try:
                message = await self.compose(member, new_level, await extras.load(self.bot.db, guild.id), await self.bot.db.get_language(guild.id, target_channel.id))
                with literal():
                    await target_channel.send(**message)
            except discord.HTTPException as exc:
                logger.info("A szintlépés üzenete nem ment ki (guild %s): %s", guild.id, exc)

        # Rewards of every level passed: one message can cross several after the rules change
        rewards = await self.bot.db.fetch_all(
            "SELECT level, role_id FROM level_rewards WHERE guild_id = ? AND level > ? AND level <= ? ORDER BY level",
            (guild.id, old_level, new_level),
        )
        for reward in rewards:
            role = guild.get_role(reward["role_id"])
            if role and role < guild.me.top_role:
                try:
                    await member.add_roles(role, reason=f"Szint jutalom: Level {reward['level']}")
                except Exception:
                    pass

    # =========================================================================
    # SLASH COMMANDS
    # =========================================================================

    @app_commands.command(name="rank", description="Saját vagy egy másik felhasználó rangjának megtekintése.")
    @app_commands.describe(member="A megtekinteni kívánt tag (opcionális)")
    async def rank(
        self, interaction: discord.Interaction, member: discord.Member | None = None
    ) -> None:
        target = member or interaction.user
        if not interaction.guild or not isinstance(target, discord.Member):
            return

        data = await self.bot.db.fetch_one(
            "SELECT * FROM levels WHERE guild_id = ? AND user_id = ?",
            (interaction.guild.id, target.id),
        )
        current_xp = data["xp"] if data else 0
        current_lvl = data["level"] if data else 0
        needed_xp = xp_for_level(current_lvl, await leveling.rules(self.bot.db, interaction.guild.id))

        # Calculate server rank position
        rows = await self.bot.db.fetch_all(
            "SELECT user_id FROM levels WHERE guild_id = ? ORDER BY level DESC, xp DESC",
            (interaction.guild.id,),
        )
        rank_pos = next((i + 1 for i, r in enumerate(rows) if r["user_id"] == target.id), len(rows) + 1)

        lang = await self.bot.db.get_language(interaction.guild.id)
        await interaction.response.defer()
        try:
            avatar = await target.display_avatar.replace(size=256, format="png").read()
        except (discord.HTTPException, discord.DiscordException, ValueError):
            avatar = None
        color = target.color if target.color.value else discord.Color(0x8B7CFF)
        picture = await asyncio.to_thread(cards.rank, target.display_name, target.name, current_lvl, current_xp, needed_xp, rank_pos, avatar, RANK_WORDS.get(lang, RANK_WORDS["en"]), f"#{color.value:06x}")
        await interaction.followup.send(file=discord.File(io.BytesIO(picture), "rank.png"))

    @app_commands.command(name="leaderboard", description="A szerver ranglistája képként.")
    @app_commands.describe(kind="Mi alapján?", period="Időszak (érménél mindig a teljes)")
    @app_commands.choices(
        kind=[app_commands.Choice(name=n, value=v) for n, v in
              (("Szint", "xp"), ("Érme", "coins"), ("Üzenetek", "messages"), ("Hangcsatornában töltött idő", "voice"), ("Nyert játékok", "wins"))],
        period=[app_commands.Choice(name=n, value=v) for n, v in (("Mindig", "all"), ("Ma", "day"), ("Elmúlt 7 nap", "week"), ("Elmúlt 30 nap", "month"))],
    )
    async def leaderboard(self, interaction: discord.Interaction, kind: str = "xp", period: str = "all") -> None:
        from bot.services import leaderboards

        guild = interaction.guild
        if not guild:
            return
        stop = self.bot.features.refuse(interaction, {"xp": "levels", "coins": "economy", "wins": "games"}.get(kind, "stats"))
        if stop:
            await interaction.response.send_message(self.bot.features.text(stop, await self.bot.db.get_language(guild.id)), ephemeral=True)
            return
        await interaction.response.defer()
        stats = self.bot.get_cog("Statisztika")
        if kind == "messages" and hasattr(stats, "_flush_messages"):
            await stats._flush_messages()   # messages of the last seconds
        board = {"kind": kind, "period": period if kind in leaderboards.PERIOD_KINDS else "all", "size": 10, "title": "", "color": "#5865F2"}
        lang = await self.bot.db.get_language(guild.id)
        if not await leaderboards.entries(self.bot.db, guild, board, lang):
            await interaction.followup.send("Még nincsenek adatok a ranglistán!")
            return
        data = await leaderboards.image(self.bot.db, guild, board, lang)
        await interaction.followup.send(file=leaderboards.picture_file(data, leaderboards.heading(board, lang)[0]))

    xp_admin = app_commands.Group(
        name="xp",
        description="XP és szintek adminisztrációja",
        default_permissions=discord.Permissions(administrator=True),
    )

    @xp_admin.command(name="info", description="Így működik a szintlépés ezen a szerveren.")
    async def xp_info(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            return
        r = await leveling.rules(self.bot.db, interaction.guild.id)
        average = (r["xp_min"] + max(r["xp_min"], r["xp_max"])) / 2
        lines = [
            f"**XP üzenetenként:** {r['xp_min']}-{max(r['xp_min'], r['xp_max'])}",
            f"**Várakozás két XP-t adó üzenet között:** {r['xp_cooldown']} mp",
            f"**Következő szint ára:** {r['level_base']} + {r['level_linear']} × szint + {r['level_quadratic']} × szint²",
            f"**Voice XP percenként:** {r['voice_xp']}" if r["voice_xp"] else "**Voice XP:** Kikapcsolva",
            "",
        ]
        for level in (1, 5, 10, 25, 50):
            total = leveling.total_xp(level, r)
            messages = math.ceil(total / average)
            hours = round(messages * r["xp_cooldown"] / 3600, 1)
            lines.append(f"Szint {level}: összesen {total} XP · kb. {messages} üzenet · legalább {hours} óra")
            if r["voice_xp"]:
                lines.append(f"Vagy csak voice-ban: {round(total / r['voice_xp'] / 60, 1)} óra")
        lines += ["", "Módosítás: `/settings change`."]
        await interaction.response.send_message(
            embed=create_embed(title="📈 Így működik a szintlépés", description="\n".join(lines), color=0x5865F2),
            ephemeral=True,
        )

    @xp_admin.command(name="reward", description="Give a role at a level. Without a role the reward is removed.")
    @app_commands.describe(level="At which level?", role="The role. Leave it out to remove the reward")
    async def reward(self, interaction: discord.Interaction, level: app_commands.Range[int, 1, 1000], role: discord.Role | None = None) -> None:
        guild, db = interaction.guild, self.bot.db
        have = {r["level"] for r in await db.fetch_all("SELECT level FROM level_rewards WHERE guild_id = ?", (guild.id,))}
        me = guild.me
        if role is None:
            await db.execute("DELETE FROM level_rewards WHERE guild_id = ? AND level = ?", (guild.id, level))
            answer = REWARD_TEXT["removed"]
        elif role.managed or role.is_default() or role.permissions.value & POWERFUL.value or not (me.guild_permissions.manage_roles and role < me.top_role):
            answer = REWARD_TEXT["role"]
        elif level not in have and len(have) >= Config.MAX_LEVEL_REWARDS:
            answer = REWARD_TEXT["limit"]
        else:
            await db.execute("DELETE FROM level_rewards WHERE guild_id = ? AND level = ?", (guild.id, level))
            await db.execute("INSERT INTO level_rewards (guild_id, level, role_id) VALUES (?, ?, ?)", (guild.id, level, role.id))
            answer = REWARD_TEXT["saved"]
        text = answer[{"hu": 1, "de": 2, "ja": 3}.get(await db.get_language(guild.id), 0)].format(level=level, role=role.mention if role else "", n=Config.MAX_LEVEL_REWARDS)
        with literal():
            await interaction.response.send_message(text, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @xp_admin.command(name="add", description="XP jóváírása egy tagnak.")
    async def add_xp(self, interaction: discord.Interaction, member: discord.Member, amount: int) -> None:
        if not interaction.guild or amount <= 0:
            await interaction.response.send_message("Érvénytelen összeg!", ephemeral=True)
            return

        await self.bot.db.execute(
            """
            INSERT INTO levels (guild_id, user_id, xp, level)
            VALUES (?, ?, ?, 0)
            ON CONFLICT(guild_id, user_id) DO UPDATE SET xp = xp + ?
            """,
            (interaction.guild.id, member.id, amount, amount),
        )
        await interaction.response.send_message(
            embed=success_embed("XP Hozzáadva", f"**{amount} XP** jóváírva neki: {member.mention}")
        )

    @xp_admin.command(name="set", description="Egy tag szintjének beállítása.")
    async def set_level(self, interaction: discord.Interaction, member: discord.Member, level: int) -> None:
        if not interaction.guild or level < 0:
            await interaction.response.send_message("Érvénytelen szint!", ephemeral=True)
            return

        await self.bot.db.execute(
            """
            INSERT INTO levels (guild_id, user_id, xp, level)
            VALUES (?, ?, 0, ?)
            ON CONFLICT(guild_id, user_id) DO UPDATE SET level = ?
            """,
            (interaction.guild.id, member.id, level, level),
        )
        await interaction.response.send_message(
            embed=success_embed("Szint Beállítva", f"{member.mention} szintje mostantól: **Level {level}**")
        )


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(LevelsCog(bot))
