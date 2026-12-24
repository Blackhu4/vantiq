"""
Reminders system storing timers in SQLite with background loop dispatching notifications.
Survives bot reboots seamlessly.
"""

from __future__ import annotations

import time
import discord
from discord import app_commands
from discord.ext import commands, tasks

from bot.core.bot import CommunityBot
from bot.core.features import running
from bot.core.reply_language import literal, translate_embed
from bot.core.utils import error_embed, info_embed, parse_duration, success_embed


class RemindersCog(commands.Cog, name="Emlékeztetők"):
    """Időzített emlékeztetők kezelése háttérfolyamattal."""

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        self.check_reminders.start()

    async def cog_unload(self) -> None:
        self.check_reminders.cancel()

    @tasks.loop(seconds=30.0)
    async def check_reminders(self) -> None:
        """Poll the database for due reminders every 30 seconds."""
        now = int(time.time())
        due = await self.bot.db.fetch_all(
            "SELECT * FROM reminders WHERE remind_at <= ? AND completed = 0", (now,)
        )

        for rem in due:
            if not running(self.bot, "reminders"):
                continue   # sent as soon as the feature is back
            # Mark completed first to avoid duplicate dispatch on slow sends
            await self.bot.db.execute(
                "UPDATE reminders SET completed = 1 WHERE id = ?", (rem["id"],)
            )

            channel = self.bot.get_channel(rem["channel_id"])
            user = self.bot.get_user(rem["user_id"])
            if user is None:   # somebody who only has the bot on their account
                try:
                    user = await self.bot.fetch_user(rem["user_id"])
                except discord.HTTPException:
                    pass

            embed = info_embed(
                "⏰ Emlékeztető!",
                f"**Üzenet:** {rem['message']}\n\n*Beállítva: <t:{rem['created_at']}:R>*",
            )

            dispatched = False
            if isinstance(channel, discord.TextChannel):
                try:
                    await channel.send(content=f"<@{rem['user_id']}>", embed=embed)
                    dispatched = True
                except Exception:
                    pass

            if not dispatched and user:
                try:
                    lang = rem.get("language") or await self.bot.db.get_language(rem["guild_id"])
                    with literal():   # a private message has no server to take the language from
                        await user.send(embed=translate_embed(embed, lang))
                except Exception:
                    pass

    @check_reminders.before_loop
    async def before_check_reminders(self) -> None:
        try:
            await self.bot.wait_until_ready()
        except RuntimeError:
            pass

    @app_commands.command(name="remind", description="Új emlékeztető beállítása.")
    @app_commands.describe(
        time="Időtartam (pl. 10m, 2h, 1d)",
        message="Mire emlékeztessen a bot?",
    )
    async def remind(
        self, interaction: discord.Interaction, time: str, message: str
    ) -> None:
        seconds = parse_duration(time)
        if not seconds or seconds < 30 or seconds > 365 * 86400:
            await interaction.response.send_message(
                embed=error_embed(
                    "Érvénytelen Időtartam",
                    "A megadott időformátum nem megfelelő! Használj pl: `15m`, `2h`, `7d`. Minimum 30 másodperc, maximum 1 év.",
                ),
                ephemeral=True,
            )
            return

        now = int(discord.utils.utcnow().timestamp())   # ``time`` is the option here
        remind_at = now + seconds

        await self.bot.db.execute(
            """
            INSERT INTO reminders (user_id, guild_id, channel_id, message, remind_at, created_at, language, completed)
            VALUES (?, ?, ?, ?, ?, ?, ?, 0)
            """,
            (
                interaction.user.id,
                interaction.guild_id,
                interaction.channel_id if interaction.guild else 0,
                message,
                remind_at,
                now,
                await self.bot.db.get_language(interaction.guild_id),
            ),
        )

        await interaction.response.send_message(
            embed=success_embed(
                "Emlékeztető Elmentve ⏰",
                f"Értesíteni foglak <t:{remind_at}:R>!\n**Üzenet:** {message}",
            ),
            ephemeral=interaction.guild is None,
        )


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(RemindersCog(bot))
