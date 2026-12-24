"""/question: the daily question, sending one in, and the review of members' questions."""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from bot.cogs.birthdays import zone
from bot.core.bot import CommunityBot
from bot.core.features import running
from bot.core.reply_language import literal
from bot.core.texts import speaker
from bot.services import extras, question as qs

logger = logging.getLogger("bot.question")
TEXT = speaker({
    "m_answer": ("Your answer", "A válaszod", "Deine Antwort", "あなたの答え"),
    "m_send": ("Send in a question", "Kérdés beküldése", "Frage einsenden", "質問を送る"),
    "m_text": ("The question", "A kérdés", "Die Frage", "質問"),
    "m_right": ("Right answer (empty = opinion)", "Helyes válasz (üres = vélemény)", "Richtige Antwort (leer = Meinung)", "正解（空欄なら意見の質問）"),
    "sent": ("📨 Thank you! A moderator will look at your question.", "📨 Köszönjük! Egy moderátor hamarosan megnézi a kérdésed.", "📨 Danke! Ein Moderator sieht sich deine Frage an.", "📨 ありがとうございます！モデレーターが確認します。"),
    "added": ("✅ Question added.", "✅ Kérdés hozzáadva.", "✅ Frage hinzugefügt.", "✅ 質問を追加しました。"),
    "closed": ("This server doesn't accept questions from members at the moment.", "Ez a szerver most nem fogad kérdéseket a tagoktól.", "Dieser Server nimmt gerade keine Fragen an.", "現在このサーバーでは質問を受け付けていません。"),
    "many": ("You already have {n} questions waiting for review.", "Már {n} kérdésed vár jóváhagyásra.", "Du hast schon {n} Fragen in der Prüfung.", "確認待ちの質問がすでに {n} 件あります。"),
    "full": ("The question list is full.", "A kérdések listája megtelt.", "Die Fragenliste ist voll.", "質問リストがいっぱいです。"),
    "none": ("There is no question yet. An admin can turn it on with `/question setup`.", "Még nincs napi kérdés. Egy admin a `/question setup` paranccsal kapcsolhatja be.", "Es gibt noch keine Frage. Ein Admin kann sie mit `/question setup` einschalten.", "まだ質問がありません。管理者は `/question setup` でオンにできます。"),
    "today": ("❓ **{text}**\n{url}", "❓ **{text}**\n{url}", "❓ **{text}**\n{url}", "❓ **{text}**\n{url}"),
    "board": ("🏆 Most right answers", "🏆 Legtöbb helyes válasz", "🏆 Meiste richtige Antworten", "🏆 正解数ランキング"),
    "empty": ("Nobody has answered right yet.", "Még senki nem válaszolt helyesen.", "Noch hat niemand richtig geantwortet.", "まだ正解者はいません。"),
    "manage": ("You need the Manage Server permission.", "Ehhez Szerver kezelése jogosultság kell.", "Dafür brauchst du das Recht „Server verwalten“.", "「サーバー管理」権限が必要です。"),
    "set": ("✅ The question of the day goes to {channel} at {hour}:00. Kinds and rewards: `/settings show topic: question`.", "✅ A napi kérdés {hour}:00-kor megy ide: {channel}. Fajták és jutalom: `/settings show topic: question`.", "✅ Die Frage des Tages kommt um {hour}:00 Uhr in {channel}. Arten und Belohnung: `/settings show topic: question`.", "✅ 毎日 {hour}:00 に {channel} へ投稿します。種類と報酬：`/settings show topic: question`"),
    "off": ("The question of the day is off.", "A napi kérdés kikapcsolva.", "Die Frage des Tages ist aus.", "今日の質問をオフにしました。"),
    "posted": ("✅ A new question is out.", "✅ Kint van az új kérdés.", "✅ Eine neue Frage ist da.", "✅ 新しい質問を投稿しました。"),
    "p_channel": ("❌ Choose a channel first: `/question setup`", "❌ Előbb válassz csatornát: `/question setup`", "❌ Wähle zuerst einen Kanal: `/question setup`", "❌ 先にチャンネルを選んでください: `/question setup`"),
    "p_rights": ("❌ I'm not allowed to send messages and embeds in that channel.", "❌ Nincs jogom üzenetet és beágyazást küldeni abba a csatornába.", "❌ Ich darf in diesem Kanal keine Nachrichten und Embeds senden.", "❌ そのチャンネルにメッセージと埋め込みを送る権限がありません。"),
    "p_empty": ("❌ There is no question of this kind right now.", "❌ Ebből a fajtából most nincs kérdés.", "❌ Von dieser Art gibt es gerade keine Frage.", "❌ この種類の質問は今ありません。"),
    "review": ("📨 Waiting for review: {n}", "📨 Jóváhagyásra vár: {n}", "📨 Zur Prüfung: {n}", "📨 確認待ち: {n}"),
    "clear": ("✅ Nothing is waiting for review.", "✅ Nincs jóváhagyásra váró kérdés.", "✅ Nichts zu prüfen.", "✅ 確認待ちの質問はありません。"),
    "yes": ("Approve", "Jóváhagyás", "Annehmen", "承認"),
    "no": ("Delete", "Törlés", "Löschen", "削除"),
    "right": ("Answer: {x}", "Válasz: {x}", "Antwort: {x}", "答え: {x}"),
})
KIND_CHOICES = [app_commands.Choice(name=n, value=v) for v, n in (("own", "Server's own question"), ("opinion", "Opinion"), ("trivia", "Trivia"), ("song", "Guess the song"), ("artist", "Guess the artist"), ("number", "Guess the number"))]


class AnswerForm(discord.ui.Modal):
    def __init__(self, cog: "QuestionCog", lang: str, message_id: int) -> None:
        super().__init__(title=TEXT(lang, "m_answer"), timeout=600)
        self.cog, self.lang, self.message_id = cog, lang, message_id
        self.field: discord.ui.TextInput = discord.ui.TextInput(label=TEXT(lang, "m_answer"), max_length=100)
        self.add_item(self.field)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.cog.check(interaction, self.message_id, self.field.value, self.lang)


class SendForm(discord.ui.Modal):
    def __init__(self, cog: "QuestionCog", lang: str) -> None:
        super().__init__(title=TEXT(lang, "m_send"), timeout=900)
        self.cog, self.lang = cog, lang
        self.text: discord.ui.TextInput = discord.ui.TextInput(label=TEXT(lang, "m_text"), style=discord.TextStyle.paragraph, min_length=5, max_length=300)
        self.right: discord.ui.TextInput = discord.ui.TextInput(label=TEXT(lang, "m_right"), required=False, max_length=100)
        self.add_item(self.text)
        self.add_item(self.right)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.cog.receive(interaction, self.text.value, self.right.value, self.lang)


class Review(discord.ui.View):
    """One question at a time, with approve and delete."""

    def __init__(self, cog: "QuestionCog", lang: str, row: dict[str, Any]) -> None:
        super().__init__(timeout=600)
        self.cog, self.lang, self.row = cog, lang, row
        self.approve.label, self.drop.label = TEXT(lang, "yes"), TEXT(lang, "no")

    async def step(self, interaction: discord.Interaction, status: str | None) -> None:
        if status:
            await self.cog.bot.db.set_question(interaction.guild_id, self.row["id"], status)
        else:
            await self.cog.bot.db.delete_question(interaction.guild_id, self.row["id"])
        self.stop()
        with literal():
            await interaction.response.edit_message(**await self.cog.review_page(interaction.guild_id, self.lang))

    @discord.ui.button(style=discord.ButtonStyle.success, emoji="✅")
    async def approve(self, interaction: discord.Interaction, _button: discord.ui.Button) -> None:
        await self.step(interaction, "approved")

    @discord.ui.button(style=discord.ButtonStyle.danger, emoji="🗑️")
    async def drop(self, interaction: discord.Interaction, _button: discord.ui.Button) -> None:
        await self.step(interaction, None)


class QuestionCog(commands.Cog, name="Napi kérdés"):
    """Napi kérdés, beküldött kérdések és találgatós játékok."""

    question = app_commands.Group(name="question", description="Question of the day: answer it or send in your own.", guild_only=True)

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot
        self.answering = asyncio.Lock()   # two quick clicks must not be paid twice

    async def cog_load(self) -> None:
        self.daily.start()

    async def cog_unload(self) -> None:
        self.daily.cancel()

    @tasks.loop(minutes=5)
    async def daily(self) -> None:
        now = datetime.now(zone())
        if not running(self.bot, "question"):
            return
        for gid in await self.bot.db.guilds_with("question_enabled"):
            guild = self.bot.get_guild(gid)
            if guild is None:
                continue
            cfg = await extras.load(self.bot.db, gid)
            if not cfg["question_enabled"] or now.hour < int(cfg["question_hour"]) or qs.state(cfg).get("day") == now.date().isoformat():
                continue
            try:
                problem = await qs.post(self.bot, guild, cfg, now.date())
                if problem:
                    logger.info("Napi kérdés nem ment ki (guild=%d): %s", gid, problem)
            except Exception:  # noqa: BLE001 - one server must not stop the others
                logger.exception("Napi kérdés hiba (guild=%d)", gid)

    @daily.before_loop
    async def _before(self) -> None:
        try:
            await self.bot.wait_until_ready()
        except RuntimeError:
            pass

    async def reply(self, interaction: discord.Interaction, text: str, hidden: bool = True) -> None:
        with literal():
            await (interaction.followup.send if interaction.response.is_done() else interaction.response.send_message)(text[:2000], ephemeral=hidden, allowed_mentions=discord.AllowedMentions.none())

    # ------------------------------------------------------------------ buttons
    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction) -> None:
        name = str((interaction.data or {}).get("custom_id") or "")
        if interaction.type is not discord.InteractionType.component or not name.startswith("vantiq:dq:") or not interaction.guild_id or interaction.message is None:
            return
        if not running(self.bot, "question"):
            return   # the bot's own check has already answered
        what, lang = name.rsplit(":", 1)[1], await self.bot.db.get_language(interaction.guild_id)
        try:
            if what == "send":
                if await self.may_send(interaction, lang):
                    await interaction.response.send_modal(SendForm(self, lang))
            elif what == "answer":
                await interaction.response.send_modal(AnswerForm(self, lang, interaction.message.id))
            elif what[1:].isdecimal():
                await self.check(interaction, interaction.message.id, what[1:], lang)
        except discord.HTTPException as exc:
            logger.info("Napi kérdés gomb hiba: %s", exc)

    async def check(self, interaction: discord.Interaction, message_id: int, text: str, lang: str) -> None:
        async with self.answering:
            reply = await qs.answer(self.bot, interaction.guild_id, interaction.user.id, message_id, text, lang)
        await self.reply(interaction, reply)

    async def may_send(self, interaction: discord.Interaction, lang: str) -> bool:
        cfg = await extras.load(self.bot.db, interaction.guild_id)
        rows = await self.bot.db.list_questions(interaction.guild_id)
        mine = sum(r["user_id"] == interaction.user.id and r["status"] == "waiting" for r in rows)
        manager = interaction.user.guild_permissions.manage_guild
        problem = TEXT(lang, "closed") if not cfg["question_submit"] and not manager else TEXT(lang, "many", n=mine) if mine >= qs.MAX_WAITING else \
            TEXT(lang, "full") if sum(r["status"] != "used" for r in rows) >= qs.MAX_STORED else None
        if problem:
            await self.reply(interaction, "❌ " + problem)
        return problem is None

    async def receive(self, interaction: discord.Interaction, text: str, right: str, lang: str) -> None:
        if not await self.may_send(interaction, lang):
            return
        manager = interaction.user.guild_permissions.manage_guild
        await self.bot.db.add_question(interaction.guild_id, interaction.user.id, " ".join(text.split()), " ".join((right or "").split()) or None, "approved" if manager else "waiting", int(time.time()))
        await self.reply(interaction, TEXT(lang, "added" if manager else "sent"))

    # ------------------------------------------------------------------ commands
    @question.command(name="today", description="Show the question of the day.")
    async def today(self, interaction: discord.Interaction) -> None:
        lang, now = await self.bot.db.get_language(interaction.guild_id), qs.state(await extras.load(self.bot.db, interaction.guild_id))
        if not now.get("message_id"):
            await self.reply(interaction, TEXT(lang, "none"))
            return
        await self.reply(interaction, TEXT(lang, "today", text=now["text"], url=f"https://discord.com/channels/{interaction.guild_id}/{now['channel_id']}/{now['message_id']}"))

    @question.command(name="submit", description="Send in a question for this server.")
    @app_commands.describe(text="Your question", answer="The right answer (empty = everybody can say their opinion)")
    async def submit(self, interaction: discord.Interaction, text: app_commands.Range[str, 5, 300], answer: app_commands.Range[str, 1, 100] | None = None) -> None:
        await self.receive(interaction, text, answer or "", await self.bot.db.get_language(interaction.guild_id))

    @question.command(name="leaderboard", description="Who answered the most questions right?")
    async def leaderboard(self, interaction: discord.Interaction) -> None:
        lang = await self.bot.db.get_language(interaction.guild_id)
        lines = [f"**{i}.** <@{r['user_id']}> · **{r['n']}**" for i, r in enumerate(await self.bot.db.question_top(interaction.guild_id), 1)]
        with literal():
            await interaction.response.send_message(embed=discord.Embed(title=TEXT(lang, "board"), description="\n".join(lines) or TEXT(lang, "empty"), color=0x8B7CFF), allowed_mentions=discord.AllowedMentions.none())

    async def manager(self, interaction: discord.Interaction) -> str | None:
        lang = await self.bot.db.get_language(interaction.guild_id)
        if interaction.user.guild_permissions.manage_guild:
            return lang
        await self.reply(interaction, "❌ " + TEXT(lang, "manage"))
        return None

    @question.command(name="setup", description="Turn the question of the day on or off (Manage Server).")
    @app_commands.describe(channel="Where should it be posted?", hour="At which hour? (0-23)", role="Mention this role", enabled="On or off")
    async def setup_command(self, interaction: discord.Interaction, channel: discord.TextChannel, hour: app_commands.Range[int, 0, 23] = 9, role: discord.Role | None = None, enabled: bool = True) -> None:
        lang = await self.manager(interaction)
        if lang is None:
            return
        await self.bot.db.update_extras(interaction.guild_id, question_enabled=int(enabled), question_channel_id=channel.id, question_hour=hour, question_role_id=role.id if role and not role.is_default() else None)
        await self.reply(interaction, TEXT(lang, "set", channel=channel.mention, hour=hour) if enabled else TEXT(lang, "off"))

    @question.command(name="post", description="Post a new question now (Manage Server).")
    @app_commands.describe(kind="Which kind? (empty = random)")
    @app_commands.choices(kind=KIND_CHOICES)
    @app_commands.checks.cooldown(2, 30, key=lambda i: i.guild_id)
    async def post(self, interaction: discord.Interaction, kind: app_commands.Choice[str] | None = None) -> None:
        lang = await self.manager(interaction)
        if lang is None:
            return
        await interaction.response.defer(ephemeral=True)
        problem = await qs.post(self.bot, interaction.guild, await extras.load(self.bot.db, interaction.guild_id), datetime.now(zone()).date(), kind.value if kind else None)
        await self.reply(interaction, TEXT(lang, f"p_{problem}" if problem else "posted"))

    async def review_page(self, guild_id: int, lang: str) -> dict[str, Any]:
        rows = await self.bot.db.list_questions(guild_id, "waiting")
        if not rows:
            return {"content": TEXT(lang, "clear"), "embed": None, "view": None}
        row = rows[0]
        card = discord.Embed(title=TEXT(lang, "review", n=len(rows)), description=f"## {row['text']}\n" + (TEXT(lang, "right", x=row["answer"]) + "\n" if row["answer"] else "") + f"<@{row['user_id']}> · <t:{row['created']}:R>", color=0x8B7CFF)
        return {"content": None, "embed": card, "view": Review(self, lang, row)}

    @question.command(name="review", description="Approve or delete the questions of members (Manage Server).")
    async def review(self, interaction: discord.Interaction) -> None:
        lang = await self.manager(interaction)
        if lang is not None:
            page = await self.review_page(interaction.guild_id, lang)
            with literal():
                await interaction.response.send_message(ephemeral=True, **{k: v for k, v in page.items() if v is not None})


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(QuestionCog(bot))
