"""/giveaway: start, edit, pause, end and draw again. The work is in bot/services/giveaways.py."""
from __future__ import annotations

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
from bot.core.utils import parse_duration
from bot.services import giveaways as gw

logger = logging.getLogger("bot.giveaways")
TEXT = speaker({
    "prize": ("Give a prize of up to 200 characters.", gw.PROBLEMS["prize"], "Gib einen Gewinn an (bis zu 200 Zeichen).", "200 文字以内で賞品を入力してください。"),
    "channel": ("Choose a text channel.", gw.PROBLEMS["channel"], "Wähle einen Textkanal.", "テキストチャンネルを選んでください。"),
    "rights": ("I'm not allowed to send messages and embeds there.", gw.PROBLEMS["rights"], "Ich darf dort keine Nachrichten und Embeds senden.", "そのチャンネルにメッセージと埋め込みを送る権限がありません。"),
    "time": ("The duration has to be between 30 seconds and 1 year, for example `30m`, `2h` or `1d`.", "Az időtartam 30 másodperc és 1 év között lehet, például `30m`, `2h` vagy `1d`.",
             "Die Dauer muss zwischen 30 Sekunden und 1 Jahr liegen, zum Beispiel `30m`, `2h` oder `1d`.", "期間は 30 秒から 1 年の間で入力してください（例: `30m`、`2h`、`1d`）。"),
    "limit": (f"Up to {gw.LIMIT} giveaways can run at the same time.", gw.PROBLEMS["limit"], f"Es können höchstens {gw.LIMIT} Gewinnspiele gleichzeitig laufen.", f"同時に開催できるのは {gw.LIMIT} 件までです。"),
    "image": ("The picture has to be a link that starts with https://", gw.PROBLEMS["image"], "Das Bild muss ein Link mit https:// sein.", "画像は https:// で始まるリンクにしてください。"),
    "started": ("🎉 The giveaway is running: {url}", "🎉 A nyereményjáték elindult: {url}", "🎉 Das Gewinnspiel läuft: {url}", "🎉 プレゼント企画を開始しました: {url}"),
    "edited": ("✅ Giveaway updated: {url}", "✅ Nyereményjáték frissítve: {url}", "✅ Gewinnspiel aktualisiert: {url}", "✅ 企画を更新しました: {url}"),
    "missing": ("❌ I can't find this giveaway. Pick one from the list or paste the message ID.", "❌ Nem találom ezt a nyereményjátékot. Válassz a listából, vagy írd be az üzenet azonosítóját.",
                "❌ Dieses Gewinnspiel finde ich nicht. Wähle eins aus der Liste oder gib die Nachrichten-ID ein.", "❌ 企画が見つかりません。一覧から選ぶか、メッセージ ID を入力してください。"),
    "still": ("❌ This giveaway is still running. Use `/giveaway end` first.", "❌ Ez a nyereményjáték még fut. Előbb: `/giveaway end`", "❌ Dieses Gewinnspiel läuft noch. Nutze zuerst `/giveaway end`.", "❌ まだ開催中です。先に `/giveaway end` を使ってください。"),
    "over": ("❌ This giveaway has already ended.", "❌ Ez a nyereményjáték már lezárult.", "❌ Dieses Gewinnspiel ist schon beendet.", "❌ この企画はすでに終了しています。"),
    "done": ("✅ Ended. Winners: {who}", "✅ Lezárva. Nyertesek: {who}", "✅ Beendet. Gewinner: {who}", "✅ 終了しました。当選者: {who}"),
    "drawn": ("✅ New winners: {who}", "✅ Új nyertesek: {who}", "✅ Neue Gewinner: {who}", "✅ 新しい当選者: {who}"),
    "nobody": ("nobody", "senki", "niemand", "なし"),
    "empty": ("❌ There is nobody left to draw.", "❌ Nincs több sorsolható jelentkező.", "❌ Es gibt niemanden mehr zum Ziehen.", "❌ 抽選できる応募者がもういません。"),
    "paused": ("⏸️ Paused. Use the same command to go on.", "⏸️ Szüneteltetve. Ugyanezzel a paranccsal folytathatod.", "⏸️ Pausiert. Mit demselben Befehl geht es weiter.", "⏸️ 一時停止しました。同じコマンドで再開できます。"),
    "resumed": ("▶️ The giveaway goes on.", "▶️ A nyereményjáték folytatódik.", "▶️ Das Gewinnspiel geht weiter.", "▶️ 企画を再開しました。"),
    "cancelled": ("🗑️ Giveaway cancelled, nobody was drawn.", "🗑️ Nyereményjáték törölve, sorsolás nélkül.", "🗑️ Gewinnspiel abgebrochen, ohne Ziehung.", "🗑️ 企画を中止しました（抽選なし）。"),
    "list": ("🎉 Running giveaways", "🎉 Futó nyereményjátékok", "🎉 Laufende Gewinnspiele", "🎉 開催中の企画"),
    "none": ("No giveaway is running. Start one with `/giveaway create`.", "Most nem fut nyereményjáték. Indítás: `/giveaway create`", "Gerade läuft kein Gewinnspiel. Starte eins mit `/giveaway create`.", "開催中の企画はありません。`/giveaway create` で開始できます。"),
    "row": ("**[{prize}]({url})** · {n} entries · {when}", "**[{prize}]({url})** · {n} jelentkező · {when}", "**[{prize}]({url})** · {n} Teilnahmen · {when}", "**[{prize}]({url})** · 応募 {n} 件 · {when}"),
})


def link(ga: dict[str, Any]) -> str:
    return f"https://discord.com/channels/{ga['guild_id']}/{ga['channel_id']}/{ga['message_id']}"


class GiveawaysCog(commands.Cog, name="Nyereményjátékok"):
    """Nyereményjátékok indítása, szerkesztése és sorsolása."""

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        self.check_giveaways.start()

    async def cog_unload(self) -> None:
        self.check_giveaways.cancel()

    @tasks.loop(seconds=15.0)
    async def check_giveaways(self) -> None:
        """Draw what has run out."""
        if not running(self.bot, "giveaways"):
            return   # drawn as soon as the feature is back
        for ga in await self.bot.db.fetch_all("SELECT * FROM giveaways WHERE end_time <= ? AND ended = 0", (int(time.time()),)):
            guild = self.bot.get_guild(ga["guild_id"])
            if guild is None or guild.unavailable:
                continue
            try:
                await gw.finish(self.bot, guild, ga)
            except Exception:  # noqa: BLE001 - one giveaway must not stop the others
                logger.exception("Sorsolási hiba (guild=%d, játék=%d)", guild.id, ga["id"])

    @check_giveaways.before_loop
    async def before_check_giveaways(self) -> None:
        try:
            await self.bot.wait_until_ready()
        except RuntimeError:
            pass

    giveaway_group = app_commands.Group(name="giveaway", description="Start and manage giveaways.", default_permissions=discord.Permissions(manage_guild=True), guild_only=True)

    async def reply(self, interaction: discord.Interaction, text: str) -> None:
        with literal():
            await (interaction.followup.send if interaction.response.is_done() else interaction.response.send_message)(text, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    async def find(self, interaction: discord.Interaction, value: str, lang: str, ended: bool | None) -> dict[str, Any] | None:
        """``value``: the choice from the list, a message ID or a message link."""
        number = value.strip().rsplit("/", 1)[-1]
        ga = await gw.get(self.bot.db, interaction.guild_id, int(number)) if number.isdecimal() and len(number) < 21 else None
        problem = "missing" if ga is None else "over" if ended is False and ga["ended"] else "still" if ended and not ga["ended"] else None
        if problem:
            await self.reply(interaction, TEXT(lang, problem))
            return None
        return ga

    async def pick(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        if not interaction.guild_id:
            return []
        again = interaction.command is not None and interaction.command.name == "reroll"
        rows = await self.bot.db.fetch_all("SELECT * FROM giveaways WHERE guild_id = ? AND ended = ? ORDER BY id DESC LIMIT 100", (interaction.guild_id, int(again)))
        return [app_commands.Choice(name=r["prize"][:100], value=str(r["message_id"])) for r in rows if current.lower() in r["prize"].lower() or current in str(r["message_id"])][:25]

    @giveaway_group.command(name="create", description="Start a giveaway.")
    @app_commands.describe(prize="What can be won?", duration="For example 30m, 12h, 7d or 2w", winners="How many winners?", channel="Channel (empty = this channel)", description="Text under the prize",
                           image="Link of a picture (https://)", color="For example #ff8800", ping_role="Mention this role", required_role="Only members with this role can join", blocked_role="Members with this role can't join",
                           min_level="Lowest level to join", min_account_days="Lowest age of the account in days", min_member_days="Lowest number of days on this server", bonus_role="This role gets more entries", bonus_entries="How many entries does the bonus role get?",
                           winner_role="Winners get this role", dm_winners="Send the winners a direct message")
    async def create_giveaway(self, interaction: discord.Interaction, prize: app_commands.Range[str, 1, 200], duration: str, winners: app_commands.Range[int, 1, gw.MAX_WINNERS] = 1, channel: discord.TextChannel | None = None,
                              description: app_commands.Range[str, 1, 1500] | None = None, image: str | None = None, color: str | None = None, ping_role: discord.Role | None = None, required_role: discord.Role | None = None,
                              blocked_role: discord.Role | None = None, min_level: app_commands.Range[int, 0, 500] = 0, min_account_days: app_commands.Range[int, 0, 3650] = 0, min_member_days: app_commands.Range[int, 0, 3650] = 0,
                              bonus_role: discord.Role | None = None, bonus_entries: app_commands.Range[int, 2, 20] = 2, winner_role: discord.Role | None = None, dm_winners: bool = True) -> None:
        lang = await self.bot.db.get_language(interaction.guild_id)
        await interaction.response.defer(ephemeral=True)
        # The bot must not hand out a role that this member couldn't give.
        if winner_role is not None and interaction.guild.owner_id != interaction.user.id and winner_role >= interaction.user.top_role:
            winner_role = None
        role = lambda r: r.id if r else None  # noqa: E731
        try:
            ga = await gw.create(self.bot, interaction.guild, interaction.user.id, prize, parse_duration(duration), winners, channel.id if channel else interaction.channel_id, {
                "description": description, "image": image, "color": color, "ping_role_id": role(ping_role), "role_id": role(required_role), "blocked_role_id": role(blocked_role), "min_level": min_level,
                "min_account_days": min_account_days, "min_member_days": min_member_days, "bonus_role_id": role(bonus_role), "bonus_entries": bonus_entries, "winner_role_id": role(winner_role), "dm": int(dm_winners)})
        except gw.GiveawayError as exc:
            await self.reply(interaction, "❌ " + TEXT(lang, exc.kind))
            return
        await self.reply(interaction, TEXT(lang, "started", url=link(ga)))

    @giveaway_group.command(name="edit", description="Change a running giveaway.")
    @app_commands.describe(giveaway="Which giveaway?", prize="New prize", duration="New duration from now (for example 2h)", winners="How many winners?", description="New text", image="Link of the new picture (https://)")
    @app_commands.autocomplete(giveaway=pick)
    async def edit_giveaway(self, interaction: discord.Interaction, giveaway: str, prize: app_commands.Range[str, 1, 200] | None = None, duration: str | None = None, winners: app_commands.Range[int, 1, gw.MAX_WINNERS] | None = None,
                            description: app_commands.Range[str, 1, 1500] | None = None, image: str | None = None) -> None:
        lang = await self.bot.db.get_language(interaction.guild_id)
        ga = await self.find(interaction, giveaway, lang, False)
        if ga is None:
            return
        await interaction.response.defer(ephemeral=True)
        values: dict[str, Any] = {k: v for k, v in {"prize": prize, "winners": winners, "description": description, "image": image}.items() if v is not None}
        try:
            if duration:
                values["seconds"] = parse_duration(duration) or 1   # 1: refused below
            ga = await gw.edit(self.bot, interaction.guild, ga, values)
        except gw.GiveawayError as exc:
            await self.reply(interaction, "❌ " + TEXT(lang, exc.kind))
            return
        await self.reply(interaction, TEXT(lang, "edited", url=link(ga)))

    @giveaway_group.command(name="end", description="End a giveaway now and draw the winners.")
    @app_commands.describe(giveaway="Which giveaway?")
    @app_commands.autocomplete(giveaway=pick)
    async def end_giveaway(self, interaction: discord.Interaction, giveaway: str) -> None:
        lang = await self.bot.db.get_language(interaction.guild_id)
        ga = await self.find(interaction, giveaway, lang, False)
        if ga is None:
            return
        await interaction.response.defer(ephemeral=True)
        winners = await gw.finish(self.bot, interaction.guild, ga)
        await self.reply(interaction, TEXT(lang, "done", who=" ".join(f"<@{u}>" for u in winners) or TEXT(lang, "nobody"))[:2000])

    @giveaway_group.command(name="reroll", description="Draw new winners of an ended giveaway.")
    @app_commands.describe(message_id="Which giveaway?", winners="How many new winners?")
    @app_commands.autocomplete(message_id=pick)
    async def reroll_giveaway(self, interaction: discord.Interaction, message_id: str, winners: app_commands.Range[int, 1, gw.MAX_WINNERS] = 1) -> None:
        lang = await self.bot.db.get_language(interaction.guild_id)
        ga = await self.find(interaction, message_id, lang, True)
        if ga is None:
            return
        await interaction.response.defer(ephemeral=True)
        new = await gw.reroll(self.bot, interaction.guild, ga, winners)
        await self.reply(interaction, TEXT(lang, "drawn", who=" ".join(f"<@{u}>" for u in new))[:2000] if new else TEXT(lang, "empty"))

    @giveaway_group.command(name="pause", description="Pause a giveaway or let it go on.")
    @app_commands.describe(giveaway="Which giveaway?")
    @app_commands.autocomplete(giveaway=pick)
    async def pause_giveaway(self, interaction: discord.Interaction, giveaway: str) -> None:
        lang = await self.bot.db.get_language(interaction.guild_id)
        ga = await self.find(interaction, giveaway, lang, False)
        if ga is None:
            return
        await interaction.response.defer(ephemeral=True)
        ga = await gw.pause(self.bot, interaction.guild, ga)
        await self.reply(interaction, TEXT(lang, "paused" if gw.options(ga)["paused"] else "resumed"))

    @giveaway_group.command(name="cancel", description="Cancel a giveaway without drawing.")
    @app_commands.describe(giveaway="Which giveaway?")
    @app_commands.autocomplete(giveaway=pick)
    async def cancel_giveaway(self, interaction: discord.Interaction, giveaway: str) -> None:
        lang = await self.bot.db.get_language(interaction.guild_id)
        ga = await self.find(interaction, giveaway, lang, False)
        if ga is None:
            return
        await interaction.response.defer(ephemeral=True)
        await gw.cancel(self.bot, interaction.guild, ga)
        await self.reply(interaction, TEXT(lang, "cancelled"))

    @giveaway_group.command(name="list", description="List the running giveaways.")
    async def list_giveaways(self, interaction: discord.Interaction) -> None:
        lang = await self.bot.db.get_language(interaction.guild_id)
        rows = [TEXT(lang, "row", prize=ga["prize"][:80].replace("]", ")"), url=link(ga), n=len(gw.entries(ga)), when="⏸️" if gw.options(ga)["paused"] else f"<t:{ga['end_time']}:R>") for ga in await gw.running(self.bot.db, interaction.guild_id)]
        text = ""
        for row in rows:   # whole rows only: a link cut in half looks broken
            if len(text) + len(row) > 4000:
                break
            text += row + "\n"
        with literal():
            await interaction.response.send_message(embed=discord.Embed(title=TEXT(lang, "list"), description=text or TEXT(lang, "none"), color=0x8B7CFF), ephemeral=True)


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(GiveawaysCog(bot))
