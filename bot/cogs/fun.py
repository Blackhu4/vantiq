"""/fun - hugs and kisses, marriages, ratings, pick-up lines, emoji mixes and picture cards."""
from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import random
import re
import time
from urllib.parse import quote as urlquote

import discord
from discord import app_commands
from discord.ext import commands

from bot.core.bot import CommunityBot
from bot.core.reply_language import literal
from bot.core.texts import speaker
from bot.core.utils import create_embed
from bot.services import board_image, cards
from bot.services.webdata import WebError, get_json

logger = logging.getLogger("bot.fun")
PINK = 0xFF7EB6
# action: (picture category, en, hu, de, ja). The texts only use {a} and {b}, so names need no endings.
ACTIONS = {
    "kiss": ("kiss", "{a} kisses {b}", "{a} csókot adott neki: {b}", "{a} küsst {b}", "{a} が {b} にキスしました"),
    "hug": ("hug", "{a} hugs {b}", "{a} megölelte őt: {b}", "{a} umarmt {b}", "{a} が {b} をハグしました"),
    "pat": ("pat", "{a} pats {b}", "{a} megsimogatta őt: {b}", "{a} streichelt {b}", "{a} が {b} をなでなでしました"),
    "cuddle": ("cuddle", "{a} cuddles with {b}", "{a} hozzábújt: {b}", "{a} kuschelt mit {b}", "{a} が {b} に寄り添いました"),
    "slap": ("slap", "{a} slaps {b}", "{a} pofon vágta őt: {b}", "{a} ohrfeigt {b}", "{a} が {b} を平手打ちしました"),
    "bite": ("bite", "{a} bites {b}", "{a} megharapta őt: {b}", "{a} beißt {b}", "{a} が {b} を噛みました"),
    "poke": ("poke", "{a} pokes {b}", "{a} megbökte őt: {b}", "{a} stupst {b} an", "{a} が {b} をつつきました"),
    "highfive": ("highfive", "{a} high-fives {b}", "{a} pacsit adott neki: {b}", "{a} gibt {b} ein High Five", "{a} が {b} とハイタッチしました"),
    "wave": ("wave", "{a} waves at {b}", "{a} integet neki: {b}", "{a} winkt {b} zu", "{a} が {b} に手を振りました"),
    "dance": ("dance", "{a} dances with {b}", "{a} vele táncol: {b}", "{a} tanzt mit {b}", "{a} が {b} と踊っています"),
    "tickle": ("tickle", "{a} tickles {b}", "{a} megcsikizte őt: {b}", "{a} kitzelt {b}", "{a} が {b} をくすぐりました"),
    "punch": ("punch", "{a} punches {b}", "{a} behúzott neki: {b}", "{a} boxt {b}", "{a} が {b} にパンチしました"),
}
RIZZ = {
    "en": ("Are you a slash command? Because my whole day starts when I type you.", "Are you Wi-Fi? Because I feel a connection.", "Are you a 404? Because I can't find anyone like you.",
           "You must be a rare drop, I have been farming for you all my life.", "If looks were ping, yours would be 1 ms.", "Are you a keyboard? Because you are just my type.",
           "Do you have a map? I got lost on your profile.", "You are the reason my notifications are on.", "Are you a save point? Because I want to come back to you.",
           "I would share my last slice of pizza with you. That is serious.", "Are you a loading screen? Because I could look at you forever.", "My uptime got better since you joined."),
    "hu": ("Te perjeles parancs vagy? Mert veled kezdődik a napom.", "Wi-Fi vagy? Mert érzem a kapcsolatot.", "Te vagy a 404? Mert nem találok hozzád hasonlót.",
           "Ritka loot lehetsz, egész életemben rád farmoltam.", "Ha a kinézet ping lenne, a tiéd 1 ms.", "Billentyűzet vagy? Mert pont az esetem vagy.",
           "Van térképed? Mert eltévedtem a profilodon.", "Miattad van bekapcsolva az értesítésem.", "Mentési pont vagy? Mert mindig hozzád térnék vissza.",
           "Neked adnám az utolsó szelet pizzámat. Ez komoly.", "Töltőképernyő vagy? Mert örökké nézném.", "Mióta beléptél, jobb az uptime-om."),
    "de": ("Bist du ein Slash-Befehl? Mit dir fängt mein Tag an.", "Bist du WLAN? Ich spüre eine Verbindung.", "Bist du eine 404? So jemanden wie dich finde ich nirgends.",
           "Du bist ein seltener Drop, ich farme schon mein Leben lang für dich.", "Bist du ein Speicherpunkt? Ich will immer wieder zu dir zurück.", "Dir würde ich mein letztes Stück Pizza geben. Das ist ernst."),
    "ja": ("あなたはWi-Fiですか？つながりを感じます。", "あなたは404ですか？あなたのような人は他に見つかりません。", "あなたはレアドロップです。ずっと探していました。",
           "あなたはセーブポイントですか？何度でも戻りたくなります。", "最後のピザ一切れをあなたにあげます。本気です。"),
}
TEXT = speaker({
    "self": ("Pick somebody else.", "Válassz valaki mást.", "Wähle jemand anderen.", "他の人を選んでください。"),
    "bot": ("Bots can't get married.", "Botok nem házasodhatnak.", "Bots können nicht heiraten.", "ボットとは結婚できません。"),
    "taken": ("{who} is already married.", "{who} már házas.", "{who} ist schon verheiratet.", "{who} はすでに結婚しています。"),
    "ask": ("{b}, will you marry {a}?", "{b}, hozzámész feleségül vagy férjül? Kérdezi: {a}", "{b}, willst du {a} heiraten?", "{b} さん、{a} さんと結婚しますか？"),
    "yes": ("Yes", "Igen", "Ja", "はい"), "no": ("No", "Nem", "Nein", "いいえ"),
    "married": ("💍 {a} and {b} are married now. Congratulations!", "💍 {a} és {b} mostantól házasok. Gratulálunk!", "💍 {a} und {b} sind jetzt verheiratet. Glückwunsch!", "💍 {a} と {b} が結婚しました。おめでとうございます！"),
    "refused": ("💔 {b} said no.", "💔 {b} nemet mondott.", "💔 {b} hat Nein gesagt.", "💔 {b} に断られました。"),
    "late": ("⌛ No answer came.", "⌛ Nem jött válasz.", "⌛ Es kam keine Antwort.", "⌛ 返事がありませんでした。"),
    "notyou": ("This question isn't for you.", "Ez a kérdés nem neked szól.", "Diese Frage ist nicht für dich.", "この質問はあなた宛てではありません。"),
    "single": ("{who} isn't married.", "{who} nem házas.", "{who} ist nicht verheiratet.", "{who} は結婚していません。"),
    "couple": ("💍 {a} and {b} have been married since {t}.", "💍 {a} és {b} házasok, ekkor óta: {t}", "💍 {a} und {b} sind verheiratet seit {t}.", "💍 {a} と {b} は {t} から結婚しています。"),
    "divorced": ("You are divorced now.", "Mostantól el vagytok válva.", "Ihr seid jetzt geschieden.", "離婚しました。"),
    "rate": ("I give {what} **{n}/10**.", "Ennyit adok rá: **{n}/10** ({what})", "Ich gebe {what} **{n}/10**.", "{what} は **{n}/10** です。"),
    "ship": ("{a} and {b}: **{n}%**", "{a} és {b}: **{n}%**", "{a} und {b}: **{n}%**", "{a} と {b}：**{n}%**"),
    "emoji": ("Give me two normal emojis, for example 😂 and 🐸.", "Két sima emojit adj meg, például: 😂 és 🐸.", "Gib zwei normale Emojis an, zum Beispiel 😂 und 🐸.", "普通の絵文字を2つ指定してください。例：😂 と 🐸"),
    "nomix": ("These two can't be mixed. Try another pair.", "Ezt a kettőt nem lehet keverni. Próbálj másik párt.", "Diese beiden lassen sich nicht mischen. Probiere ein anderes Paar.", "この2つは混ぜられません。別の組み合わせをお試しください。"),
    "empty": ("There is no text in this message.", "Ebben az üzenetben nincs szöveg.", "In dieser Nachricht ist kein Text.", "このメッセージにはテキストがありません。"),
})
NO_PING = discord.AllowedMentions.none()


def percent(*parts: int) -> int:
    """The same pair or person gets the same number for the whole day."""
    seed = ":".join(map(str, sorted(parts))) + time.strftime(":%Y%j")
    return int(hashlib.sha256(seed.encode()).hexdigest()[:8], 16) % 101


class Proposal(discord.ui.View):
    def __init__(self, cog: "FunCog", a: discord.abc.User, b: discord.abc.User, lang: str, guild_id: int) -> None:
        super().__init__(timeout=300)
        self.cog, self.a, self.b, self.lang, self.guild_id, self.message = cog, a, b, lang, guild_id, None
        for key, style in (("yes", discord.ButtonStyle.success), ("no", discord.ButtonStyle.secondary)):
            button = discord.ui.Button(label=TEXT(lang, key), style=style)
            button.callback = self.answer(key == "yes")
            self.add_item(button)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.b.id:
            return True
        await interaction.response.send_message(TEXT(self.lang, "notyou"), ephemeral=True)
        return False

    def answer(self, yes: bool):
        async def callback(interaction: discord.Interaction) -> None:
            self.stop()
            text = TEXT(self.lang, "refused", b=self.b.mention)
            if yes:
                busy = next((m for m, row in [(m, await self.cog.partner(self.guild_id, m.id)) for m in (self.a, self.b)] if row), None)
                if busy:
                    text = TEXT(self.lang, "taken", who=busy.mention)
                else:
                    await self.cog.bot.db.marry(self.guild_id, self.a.id, self.b.id, int(time.time()))
                    text = TEXT(self.lang, "married", a=self.a.mention, b=self.b.mention)
            with literal():
                await interaction.response.edit_message(content=text, view=None, allowed_mentions=NO_PING)
        return callback

    async def on_timeout(self) -> None:
        if self.message:
            try:
                with literal():
                    await self.message.edit(content=TEXT(self.lang, "late"), view=None)
            except discord.HTTPException:
                pass


class FunCog(commands.Cog, name="Fun"):
    """Szórakoztató parancsok."""

    fun = app_commands.Group(name="fun", description="Ratings, pick-up lines, quotes and funny pictures.", guild_only=True)
    roleplay = app_commands.Group(name="roleplay", description="Hugs, kisses, marriages and other actions.", guild_only=True)

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot

    async def lang(self, interaction: discord.Interaction) -> str:
        return await self.bot.db.get_language(interaction.guild_id)

    async def partner(self, guild_id: int, user_id: int) -> dict | None:
        return await self.bot.db.get_marriage(guild_id, user_id)

    async def act(self, interaction: discord.Interaction, name: str, member: discord.User) -> None:
        lang = await self.lang(interaction)
        if member.id == interaction.user.id:
            await interaction.response.send_message(TEXT(lang, "self"), ephemeral=True)
            return
        await interaction.response.defer()
        kind, *texts = ACTIONS[name]
        line = texts[{"en": 0, "hu": 1, "de": 2, "ja": 3}.get(lang, 0)].format(a=f"**{discord.utils.escape_markdown(interaction.user.display_name)}**", b=f"**{discord.utils.escape_markdown(member.display_name)}**")
        embed = create_embed(description=line, color=PINK)
        try:
            data = await get_json(self.bot.session, f"https://nekos.best/api/v2/{kind}", keep=0)
            row = data["results"][0]
            embed.set_image(url=row["url"])
            embed.set_footer(text=f"{row.get('anime_name') or ''} · nekos.best".strip(" ·"))
        except (WebError, KeyError, IndexError, TypeError):
            pass   # the sentence alone is fine too
        with literal():
            await interaction.followup.send(content=member.mention, embed=embed, allowed_mentions=discord.AllowedMentions(users=[member]))

    # ---------------------------------------------------------------- marriage
    @roleplay.command(name="marry", description="Ask somebody to marry you.")
    @app_commands.describe(member="Who do you want to marry?")
    async def marry(self, interaction: discord.Interaction, member: discord.User) -> None:
        lang, me = await self.lang(interaction), interaction.user
        problem = TEXT(lang, "self") if member.id == me.id else TEXT(lang, "bot") if member.bot else None
        for person in (me, member):
            if problem is None and await self.partner(interaction.guild_id, person.id):
                problem = TEXT(lang, "taken", who=person.mention)
        if problem:
            await interaction.response.send_message(problem, ephemeral=True, allowed_mentions=NO_PING)
            return
        view = Proposal(self, me, member, lang, interaction.guild_id or 0)
        with literal():
            await interaction.response.send_message("💍 " + TEXT(lang, "ask", a=me.mention, b=member.mention), view=view, allowed_mentions=discord.AllowedMentions(users=[member]))
        view.message = await interaction.original_response()

    @roleplay.command(name="divorce", description="End your marriage.")
    async def divorce(self, interaction: discord.Interaction) -> None:
        lang = await self.lang(interaction)
        done = await self.bot.db.divorce(interaction.guild_id, interaction.user.id)
        await interaction.response.send_message(TEXT(lang, "divorced") if done else TEXT(lang, "single", who=interaction.user.mention), ephemeral=not done, allowed_mentions=NO_PING)

    @roleplay.command(name="marriage", description="Who is somebody married to?")
    @app_commands.describe(member="Empty = you")
    async def marriage(self, interaction: discord.Interaction, member: discord.User | None = None) -> None:
        lang, who = await self.lang(interaction), member or interaction.user
        row = await self.partner(interaction.guild_id, who.id)
        text = TEXT(lang, "couple", a=who.mention, b=f"<@{row['partner_id']}>", t=f"<t:{row['since']}:D>") if row else TEXT(lang, "single", who=who.mention)
        await interaction.response.send_message(text, allowed_mentions=NO_PING)

    # ---------------------------------------------------------------- numbers and lines
    @fun.command(name="rate", description="Rate a member from 0 to 10.")
    @app_commands.describe(member="Empty = you")
    async def rate(self, interaction: discord.Interaction, member: discord.User | None = None) -> None:
        who = member or interaction.user
        n = round(percent(who.id, 7) / 10)
        await interaction.response.send_message("⭐" * max(1, n // 2) + " " + TEXT(await self.lang(interaction), "rate", what=who.mention, n=n), allowed_mentions=NO_PING)

    @fun.command(name="rateserver", description="Rate this server from 0 to 10.")
    async def rateserver(self, interaction: discord.Interaction) -> None:
        n = round(percent(interaction.guild_id, 7) / 10)
        name = f"**{discord.utils.escape_markdown(interaction.guild.name)}**"
        await interaction.response.send_message("⭐" * max(1, n // 2) + " " + TEXT(await self.lang(interaction), "rate", what=name, n=n), allowed_mentions=NO_PING)

    @fun.command(name="ship", description="How well do two members fit together?")
    @app_commands.describe(first="First member", second="Second member (empty = you)")
    async def ship(self, interaction: discord.Interaction, first: discord.User, second: discord.User | None = None) -> None:
        other = second or interaction.user
        n = 100 if first.id == other.id else percent(first.id, other.id)
        bar = "❤️" * round(n / 10) + "🖤" * (10 - round(n / 10))
        await interaction.response.send_message(f"{TEXT(await self.lang(interaction), 'ship', a=first.mention, b=other.mention, n=n)}\n{bar}", allowed_mentions=NO_PING)

    @fun.command(name="rizz", description="A pick-up line for somebody.")
    @app_commands.describe(member="Who is it for?", language="Language of the line (empty = the server's language)")
    @app_commands.choices(language=[app_commands.Choice(name=n, value=v) for v, n in (("en", "English"), ("hu", "Magyar"), ("de", "Deutsch"), ("ja", "日本語"))])
    async def rizz(self, interaction: discord.Interaction, member: discord.User | None = None, language: app_commands.Choice[str] | None = None) -> None:
        line = random.choice(RIZZ.get(language.value if language else await self.lang(interaction), RIZZ["en"]))
        with literal():
            await interaction.response.send_message(f"{member.mention + ' ' if member else ''}{line}", allowed_mentions=discord.AllowedMentions(users=[member] if member else False))

    # ---------------------------------------------------------------- pictures
    @fun.command(name="emojimix", description="Mix two emojis into one picture.")
    @app_commands.describe(first="First emoji", second="Second emoji")
    async def emojimix(self, interaction: discord.Interaction, first: app_commands.Range[str, 1, 12], second: app_commands.Range[str, 1, 12]) -> None:
        lang, pair = await self.lang(interaction), (first.strip(), second.strip())
        if any(re.search(r"[\w<>:/?#%&]", e, re.ASCII) or not e for e in pair):
            await interaction.response.send_message(TEXT(lang, "emoji"), ephemeral=True)
            return
        await interaction.response.defer()
        a, b = (urlquote(e, safe="") for e in pair)
        data = None
        for url in (f"https://emojik.vercel.app/s/{a}_{b}?size=512", f"https://emoji-kitchen-api.vercel.app/mix/{a}/{b}"):
            try:
                data = await get_json(self.bot.session, url, keep=3600, body=False)
            except WebError:
                continue
            if data[:4] in (b"\x89PNG", b"RIFF"):
                break
            data = None
        if not data:
            await interaction.followup.send(TEXT(lang, "nomix"), ephemeral=True)
            return
        await interaction.followup.send(file=discord.File(io.BytesIO(data), "emojimix.png" if data[:4] == b"\x89PNG" else "emojimix.webp"))

    async def send_quote(self, interaction: discord.Interaction, text: str, author: discord.abc.User, light: bool) -> None:
        if not text.strip():
            await interaction.response.send_message(TEXT(await self.lang(interaction), "empty"), ephemeral=True)
            return
        await interaction.response.defer()
        try:
            face = await asyncio.wait_for(author.display_avatar.replace(size=1024, static_format="png").read(), 8)
        except (discord.HTTPException, asyncio.TimeoutError, OSError, ValueError):
            face = None
        name = board_image.readable(author.display_name, author.name)
        data = await asyncio.to_thread(cards.quote, cards.plain(text, interaction.guild)[:400], name, face, light)
        await interaction.followup.send(file=discord.File(io.BytesIO(data), "quote.png"))

    @fun.command(name="quote", description="Turn a text into a quote picture.")
    @app_commands.describe(text="The quote", light="Light background")
    async def quote(self, interaction: discord.Interaction, text: app_commands.Range[str, 1, 400], light: bool = False) -> None:
        # Always the person who typed it: a made-up quote must not look like somebody else's words.
        await self.send_quote(interaction, text, interaction.user, light)

    @fun.command(name="spotifylyrics", description="Your favourite song lines as a picture.")
    @app_commands.describe(text="The lines, use | for a new line", song="Title of the song", artist="Artist", color="Color, for example #1f8a5b", cover="Cover picture")
    async def spotifylyrics(self, interaction: discord.Interaction, text: app_commands.Range[str, 1, 300], song: app_commands.Range[str, 1, 100], artist: app_commands.Range[str, 1, 100],
                            color: app_commands.Range[str, 4, 7] | None = None, cover: discord.Attachment | None = None) -> None:
        await interaction.response.defer()
        shade = color if color and re.fullmatch(r"#[0-9a-fA-F]{6}", color) else random.choice(("#1f8a5b", "#5b4bc4", "#b8434e", "#2c6fb0", "#c26a1f", "#3b3f4a"))
        art = None
        if cover and cover.size < 8_000_000 and (cover.content_type or "").startswith("image/"):
            try:
                art = await cover.read()
            except discord.HTTPException:
                pass
        data = await asyncio.to_thread(cards.lines_card, text.replace("|", "\n"), song, artist, art, shade)
        await interaction.followup.send(file=discord.File(io.BytesIO(data), "lyrics.png"))


def _action(name: str) -> None:
    async def run(self: FunCog, interaction: discord.Interaction, member: discord.User) -> None:
        await self.act(interaction, name, member)
    run.__name__ = f"act_{name}"
    run.__qualname__ = f"FunCog.act_{name}"
    FunCog.roleplay.command(name=name, description=ACTIONS[name][1].format(a="", b="somebody").strip().capitalize() + ".")(app_commands.describe(member="Who?")(run))


for _name in ACTIONS:
    _action(_name)


async def quote_message(interaction: discord.Interaction, message: discord.Message) -> None:
    await interaction.client.get_cog("Fun").send_quote(interaction, message.content or "", message.author, False)


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(FunCog(bot))
    bot.tree.add_command(app_commands.ContextMenu(name="Quote", callback=quote_message))
