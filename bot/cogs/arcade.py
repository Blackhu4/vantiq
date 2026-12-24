"""/arcade and /game twentyone: small games with the coins of the server.

Most games are played with coins: they leave the wallet before the game starts (``Database.spend`` is atomic, so a double click
or a crash can't create any), a win pays them back with more, and a lost game costs them. ``reflex`` and ``sequence`` cost
nothing and pay a little, at most ``DAILY_COINS`` a day. Coins can't be bought or turned into money.
"""
from __future__ import annotations

import asyncio
import contextlib
import datetime
import random
import time
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from bot.core.bot import CommunityBot
from bot.core.reply_language import literal
from bot.core.texts import speaker
from bot.services import economy as eco
from config import Config

DAILY_COINS = 1500
MIN_COINS, MAX_COINS = 10, 50_000
EDGE = .96                          # what the bot leaves of the fair prize
COOLDOWN = 3.0
_rng = random.SystemRandom()

TEXT = speaker({
    "wait": ("⏳ Wait **{s}** more seconds.", "⏳ Várj még **{s}** másodpercet.", "⏳ Warte noch **{s}** Sekunden.", "⏳ あと **{s}** 秒お待ちください。"),
    "own": ("This is somebody else's game.", "Ez valaki más játéka.", "Das ist das Spiel von jemand anderem.", "ほかの人のゲームです。"),
    "won": ("🎉 You won **{n:,}** 🪙!", "🎉 Nyertél **{n:,}** 🪙-t!", "🎉 Du hast **{n:,}** 🪙 gewonnen!", "🎉 **{n:,}** 🪙 獲得しました！"),
    "cap": ("🎉 You won! You already earned today's {n:,} 🪙 from games, more tomorrow.", "🎉 Nyertél! A mai {n:,} 🪙 játékból már megvan, holnap jön a többi.", "🎉 Gewonnen! Die heutigen {n:,} 🪙 aus Spielen hast du schon, morgen geht es weiter.", "🎉 勝ちました！今日のゲーム報酬 {n:,} 🪙 は獲得済みです。続きはまた明日。"),
    "nothing": ("Not this time.", "Most nem jött össze.", "Diesmal nicht.", "残念！"),
    "lost": ("💸 You lost **{n:,}** 🪙.", "💸 Elveszítettél **{n:,}** 🪙-t.", "💸 Du hast **{n:,}** 🪙 verloren.", "💸 **{n:,}** 🪙 失いました。"),
    "back": ("🤝 A draw, you get your coins back.", "🤝 Döntetlen, visszakapod az érméidet.", "🤝 Unentschieden, du bekommst deine Münzen zurück.", "🤝 引き分けです。コインは戻ります。"),
    "poor": ("❌ You don't have that many coins. In your wallet: **{n:,}** 🪙", "❌ Nincs ennyi érméd. A pénztárcádban: **{n:,}** 🪙", "❌ So viele Münzen hast du nicht. In deiner Geldbörse: **{n:,}** 🪙", "❌ コインが足りません。財布：**{n:,}** 🪙"),
    "maximum": ("❌ You can play with {low:,} to {high:,} 🪙.", "❌ {low:,} és {high:,} 🪙 között játszhatsz.", "❌ Du kannst mit {low:,} bis {high:,} 🪙 spielen.", "❌ {low:,}〜{high:,} 🪙 で遊べます。"),
    "where": ("❌ Choose red, black, even, odd, 1-18, 19-36 or a number from 0 to 36.", "❌ Válassz: piros, fekete, páros, páratlan, 1-18, 19-36 vagy egy szám 0 és 36 között.", "❌ Wähle rot, schwarz, gerade, ungerade, 1-18, 19-36 oder eine Zahl von 0 bis 36.", "❌ 赤、黒、偶数、奇数、1-18、19-36、または0〜36の数字を選んでください。"),
    "landed_on": ("{dot} **{x}**", "{dot} **{x}**", "{dot} **{x}**", "{dot} **{x}**"),
    "double": ("Double", "Duplázom", "Verdoppeln", "2倍にする"),
    "t_reels": ("🍒 Three in a row", "🍒 Három egyforma", "🍒 Drei in einer Reihe", "🍒 3つそろえよう"), "t_wheel": ("🎡 Lucky wheel", "🎡 Szerencsekerék", "🎡 Glücksrad", "🎡 ラッキーホイール"),
    "draw": ("🤝 A draw.", "🤝 Döntetlen.", "🤝 Unentschieden.", "🤝 引き分けです。"),
    "foot": ("Wallet: {wallet:,} 🪙", "Pénztárca: {wallet:,} 🪙", "Geldbörse: {wallet:,} 🪙", "財布：{wallet:,} 🪙"),
    "you": ("You", "Te", "Du", "あなた"), "bot": ("Bot", "Bot", "Bot", "ボット"),
    "t_coinflip": ("🪙 Heads or tails", "🪙 Fej vagy írás", "🪙 Kopf oder Zahl", "🪙 表か裏か"), "t_dice": ("🎲 Dice duel", "🎲 Kockapárbaj", "🎲 Würfelduell", "🎲 サイコロ対決"),
    "t_higherlower": ("🔢 Higher or lower", "🔢 Nagyobb vagy kisebb", "🔢 Höher oder tiefer", "🔢 大きい？小さい？"), "t_treasure": ("💎 Treasure hunt", "💎 Kincskeresés", "💎 Schatzsuche", "💎 宝探し"),
    "t_rocket": ("🚀 Rocket", "🚀 Rakéta", "🚀 Rakete", "🚀 ロケット"), "t_reflex": ("⚡ Reflex", "⚡ Reflex", "⚡ Reflex", "⚡ 反射神経"), "t_sequence": ("🧠 Remember the order", "🧠 Jegyezd meg a sorrendet", "🧠 Merk dir die Reihenfolge", "🧠 順番を覚えよう"),
    "t_twentyone": ("🃏 Twenty-one", "🃏 Huszonegy", "🃏 Einundzwanzig", "🃏 21"),
    "heads": ("Heads", "Fej", "Kopf", "表"), "tails": ("Tails", "Írás", "Zahl", "裏"),
    "higher": ("Higher", "Nagyobb", "Höher", "大きい"), "lower": ("Lower", "Kisebb", "Tiefer", "小さい"), "take": ("Take {n:,} 🪙", "Kiveszem: {n:,} 🪙", "{n:,} 🪙 nehmen", "{n:,} 🪙 を受け取る"),
    "number": ("The number is **{x}** (1-13). Will the next one be higher or lower?\nPrize now: **{n:,}** 🪙", "A szám: **{x}** (1-13). A következő nagyobb vagy kisebb lesz?\nA nyeremény most: **{n:,}** 🪙",
               "Die Zahl ist **{x}** (1-13). Ist die nächste höher oder tiefer?\nPreis jetzt: **{n:,}** 🪙", "数字は **{x}**（1〜13）。次は大きい？小さい？\n現在の賞品：**{n:,}** 🪙"),
    "next": ("The next number was **{x}**.", "A következő szám: **{x}**.", "Die nächste Zahl war **{x}**.", "次の数字は **{x}** でした。"),
    "field": ("Find gems and avoid the {m} stones.\nPrize now: **{n:,}** 🪙", "Keress drágaköveket, és kerüld el a {m} követ.\nA nyeremény most: **{n:,}** 🪙", "Finde Edelsteine und meide die {m} Steine.\nPreis jetzt: **{n:,}** 🪙", "宝石を探そう。石は {m} 個。\n現在の賞品：**{n:,}** 🪙"),
    "stone": ("That was a stone.", "Ez kő volt.", "Das war ein Stein.", "石でした。"),
    "fly": ("Height: **{km} km** · prize: **{n:,}** 🪙\nLand before the fuel runs out!", "Magasság: **{km} km** · nyeremény: **{n:,}** 🪙\nSzállj le, mielőtt elfogy az üzemanyag!", "Höhe: **{km} km** · Preis: **{n:,}** 🪙\nLande, bevor der Treibstoff ausgeht!", "高度：**{km} km**・賞品：**{n:,}** 🪙\n燃料が切れる前に着陸しよう！"),
    "land": ("Land", "Leszállok", "Landen", "着陸"), "landed": ("You landed safely from **{km} km**.", "Biztonságban leszálltál **{km} km**-ről.", "Du bist aus **{km} km** sicher gelandet.", "**{km} km** から無事に着陸しました。"),
    "empty": ("The fuel ran out at **{km} km**.", "Az üzemanyag **{km} km**-nél elfogyott.", "Der Treibstoff war bei **{km} km** leer.", "**{km} km** で燃料が切れました。"),
    "ready": ("Wait until the button turns green, then press it as fast as you can.", "Várj, amíg a gomb zöld lesz, és nyomd meg, amilyen gyorsan csak tudod.", "Warte, bis der Button grün wird, und drücke ihn dann so schnell du kannst.", "ボタンが緑になったら、できるだけ早く押してください。"),
    "steady": ("Wait…", "Várj…", "Warte…", "待って…"), "now": ("NOW!", "MOST!", "JETZT!", "今！"), "early": ("Too early!", "Túl korán!", "Zu früh!", "早すぎます！"),
    "late": ("Too late.", "Elkéstél.", "Zu spät.", "時間切れです。"), "speed": ("Your time: **{ms} ms**", "Az időd: **{ms} ms**", "Deine Zeit: **{ms} ms**", "タイム：**{ms} ms**"),
    "learn": ("Remember this order:\n## {row}", "Jegyezd meg ezt a sorrendet:\n## {row}", "Merk dir diese Reihenfolge:\n## {row}", "この順番を覚えてください：\n## {row}"),
    "repeat": ("Press them in the same order. {done} / {all}", "Nyomd meg őket ugyanebben a sorrendben. {done} / {all}", "Drücke sie in derselben Reihenfolge. {done} / {all}", "同じ順番で押してください。{done} / {all}"),
    "was": ("The right order was: {row}", "A helyes sorrend: {row}", "Die richtige Reihenfolge war: {row}", "正しい順番：{row}"),
    "aim": ("Get closer to 21 than the bot, but not above it.", "Legyél közelebb a 21-hez, mint a bot, de ne menj fölé.", "Komm näher an 21 als der Bot, aber nicht darüber.", "ボットより21に近づけよう。超えたら負けです。"),
    "card": ("Another card", "Még egy lap", "Noch eine Karte", "もう1枚"), "stop": ("Enough", "Elég", "Genug", "ストップ"),
    "stats": ("📊 Games of {name}", "📊 {name} játékai", "📊 Spiele von {name}", "📊 {name} のゲーム"),
    "body": ("Played: **{games:,}** · Won: **{wins:,}** ({rate}%)\nPlayed with: **{used:,}** 🪙 · Balance: **{profit:+,}** 🪙\nBiggest win: **{best:,}** 🪙", "Játszott: **{games:,}** · Nyert: **{wins:,}** ({rate}%)\nEnnyivel játszott: **{used:,}** 🪙 · Mérleg: **{profit:+,}** 🪙\nLegnagyobb nyeremény: **{best:,}** 🪙",
             "Gespielt: **{games:,}** · Gewonnen: **{wins:,}** ({rate}%)\nGespielt mit: **{used:,}** 🪙 · Bilanz: **{profit:+,}** 🪙\nGrößter Gewinn: **{best:,}** 🪙", "プレイ：**{games:,}**・勝ち：**{wins:,}**（{rate}%）\n使ったコイン：**{used:,}** 🪙・収支：**{profit:+,}** 🪙\n最高獲得：**{best:,}** 🪙"),
})


def _today() -> str:
    return str(datetime.datetime.now(datetime.timezone.utc).date())


def earned(data: dict[str, Any], today: str | None = None) -> int:
    """Coins that this member already got from games today."""
    row = data.get("arcade") or {}
    return int(row.get("coins") or 0) if row.get("day") == (today or _today()) else 0


CARD_RANKS = ["A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K"]


def hand_value(cards: list[str]) -> int:
    total = sum(11 if c == "A" else 10 if c in "JQK" or c == "10" else int(c) for c in cards)
    aces = cards.count("A")
    while total > 21 and aces:
        total -= 10
        aces -= 1
    return total


FRUITS = {"🍒": 30, "🍋": 25, "🍇": 20, "🔔": 13, "💎": 8, "7️⃣": 4}
THREE = {"🍒": 5, "🍋": 8, "🍇": 12, "🔔": 25, "💎": 80, "7️⃣": 400}   # pays back about 97% in the long run


def reels_factor(row: list[str]) -> float:
    a, b, c = row
    return THREE[a] if a == b == c else 1.0 if a == b or b == c or a == c else 0.0


RED = {1, 3, 5, 7, 9, 12, 14, 16, 18, 19, 21, 23, 25, 27, 30, 32, 34, 36}


def wheel_factor(guess: str, n: int) -> int | None:
    """What a guess on the wheel (0-36) is worth when it stops at ``n``. None: there is no such guess."""
    guess = guess.strip().lower()
    groups = {("red", "piros", "rot", "赤", "rojo", "rouge"): n in RED, ("black", "fekete", "schwarz", "黒", "negro", "noir"): n != 0 and n not in RED, ("even", "páros", "paros", "gerade", "偶数", "par", "pair"): n != 0 and n % 2 == 0,
              ("odd", "páratlan", "paratlan", "ungerade", "奇数", "impar", "impair"): n % 2 == 1, ("1-18",): 1 <= n <= 18, ("19-36",): 19 <= n <= 36}
    for names, hit in groups.items():
        if guess in names:
            return 2 if hit else 0
    if guess.isascii() and guess.isdigit() and int(guess) <= 36:
        return 36 if int(guess) == n else 0
    return None


def fuel() -> float:
    """How far the rocket gets, as a multiplier. 3 of 100 flights end at the start."""
    return max(1.0, round(.97 / (1.0 - _rng.random()), 2))


# ---------------------------------------------------------------- views
class ArcadeGame(discord.ui.View):
    """One game of one member. ``coins`` already left the wallet. ``end`` pays once and closes the game; doing nothing keeps what was
    already reached."""
    title = ""

    def __init__(self, cog: ArcadeCog, interaction: discord.Interaction, lang: str, coins: int = 0, timeout: float = 90) -> None:
        super().__init__(timeout=timeout)
        self.cog, self.first, self.lang, self.coins, self.factor, self.over = cog, interaction, lang, coins, 1.0, False
        if coins:
            cog.open.add(self)

    @property
    def prize(self) -> int:
        return int(self.coins * self.factor)

    def text(self) -> str:
        raise NotImplementedError

    def draw(self) -> None:
        raise NotImplementedError

    def card(self, text: str, color: int = Config.COLOR_PRIMARY) -> discord.Embed:
        return discord.Embed(title=TEXT(self.lang, "t_" + self.title), description=text, color=color)

    async def begin(self) -> None:
        self.draw()
        with literal():
            await self.first.response.send_message(embed=self.card(self.text()), view=self)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.first.user.id:
            return True
        with literal():
            await interaction.response.send_message(TEXT(self.lang, "own"), ephemeral=True)
        return False

    def add(self, label: str | None, press: Any, *, emoji: str | None = None, style: discord.ButtonStyle = discord.ButtonStyle.secondary, off: bool = False, row: int | None = None) -> None:
        item: discord.ui.Button = discord.ui.Button(label=label, emoji=emoji, style=style, disabled=off, row=row)
        item.callback = press
        self.add_item(item)

    async def go_on(self, interaction: discord.Interaction) -> None:
        self.draw()
        with literal():
            await interaction.response.edit_message(embed=self.card(self.text()), view=self)

    async def end(self, interaction: discord.Interaction | None, prize: int, note: str, draw: bool = False) -> None:
        """``prize``: everything that goes back to the member, their own coins included."""
        if self.over:
            return
        self.over = True
        self.stop()
        self.cog.open.discard(self)
        embed = await self.cog.result(self.first, self.lang, self.title, note, self.coins, prize, draw)
        self.draw()
        view = self if self.children else None
        with literal(), contextlib.suppress(discord.HTTPException):
            if interaction and not interaction.response.is_done():
                await interaction.response.edit_message(embed=embed, view=view)
            else:
                await self.first.edit_original_response(embed=embed, view=view)

    async def take(self, interaction: discord.Interaction) -> None:
        await self.end(interaction, self.prize, "")

    async def on_timeout(self) -> None:
        await self.end(None, self.prize, "")


class HigherLower(ArcadeGame):
    title = "higherlower"

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.number, self.steps = _rng.randint(4, 10), 0

    def text(self) -> str:
        return TEXT(self.lang, "number", x=self.number, n=self.prize)

    def draw(self) -> None:
        self.clear_items()
        if not self.over:
            self.add(TEXT(self.lang, "higher"), lambda i: self.guess(i, True), emoji="🔼", off=self.number == 13)
            self.add(TEXT(self.lang, "lower"), lambda i: self.guess(i, False), emoji="🔽", off=self.number == 1)
            self.add(TEXT(self.lang, "take", n=self.prize), self.take, style=discord.ButtonStyle.success, off=not self.steps)

    async def guess(self, interaction: discord.Interaction, up: bool) -> None:
        if self.over:
            return
        following = _rng.choice([n for n in range(1, 14) if n != self.number])
        chance = (13 - self.number if up else self.number - 1) / 12
        right, self.number = (following > self.number) == up, following
        if not right:
            await self.end(interaction, 0, TEXT(self.lang, "next", x=following))
            return
        self.steps, self.factor = self.steps + 1, self.factor * max(1.0, EDGE / chance)
        await (self.end(interaction, self.prize, TEXT(self.lang, "next", x=following)) if self.steps >= 10 else self.go_on(interaction))


class Treasure(ArcadeGame):
    title = "treasure"

    def __init__(self, cog: ArcadeCog, interaction: discord.Interaction, lang: str, coins: int, stones: int = 3) -> None:
        super().__init__(cog, interaction, lang, coins)
        self.stones, self.open = set(_rng.sample(range(16), stones)), set()

    def text(self) -> str:
        return TEXT(self.lang, "field", m=len(self.stones), n=self.prize)

    def draw(self) -> None:
        self.clear_items()
        for n in range(16):
            seen = n in self.open or self.over
            self.add(None if seen else "\u200b", lambda i, n=n: self.dig(i, n), emoji=("🪨" if n in self.stones else "💎") if seen else None, row=n // 4, off=seen,
                     style=discord.ButtonStyle.danger if n in self.open and n in self.stones else discord.ButtonStyle.success if n in self.open else discord.ButtonStyle.secondary)
        if not self.over:
            self.add(TEXT(self.lang, "take", n=self.prize), self.take, style=discord.ButtonStyle.primary, off=not self.open, row=4)

    async def dig(self, interaction: discord.Interaction, field: int) -> None:
        if self.over or field in self.open:
            return
        left = 16 - len(self.open)
        self.open.add(field)
        if field in self.stones:
            await self.end(interaction, 0, TEXT(self.lang, "stone"))
            return
        self.factor *= (EDGE if len(self.open) == 1 else 1) * left / (left - len(self.stones))
        await (self.end(interaction, self.prize, "") if len(self.open) == 16 - len(self.stones) else self.go_on(interaction))


class Rocket(ArcadeGame):
    title = "rocket"

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.fuel, self.landed = fuel(), asyncio.Event()

    @property
    def km(self) -> int:
        return round((self.factor - 1) * 100)

    def text(self) -> str:
        return TEXT(self.lang, "fly", km=self.km, n=self.prize)

    def draw(self) -> None:
        self.clear_items()
        if not self.over:
            self.add(TEXT(self.lang, "land"), self.press, emoji="🪂", style=discord.ButtonStyle.success)

    async def press(self, interaction: discord.Interaction) -> None:
        self.landed.set()
        await self.end(interaction, self.prize, TEXT(self.lang, "landed", km=self.km))

    async def on_timeout(self) -> None:
        pass   # ``fly`` ends it

    async def fly(self) -> None:
        for _ in range(60):
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self.landed.wait(), 1.5)
            if self.landed.is_set() or self.over:
                return
            higher = round(self.factor * 1.12 + .03, 2)
            if higher >= self.fuel:
                self.factor = self.fuel
                await self.end(None, 0, TEXT(self.lang, "empty", km=self.km))
                return
            self.factor = higher
            with literal(), contextlib.suppress(discord.HTTPException):
                await self.first.edit_original_response(embed=self.card(self.text()), view=self)
        await self.end(None, self.prize, TEXT(self.lang, "landed", km=self.km))


class Reflex(ArcadeGame):
    title = "reflex"

    def __init__(self, *args: Any) -> None:
        super().__init__(*args, timeout=60)
        self.green = 0.0

    def text(self) -> str:
        return TEXT(self.lang, "ready")

    def draw(self) -> None:
        self.clear_items()
        if not self.over:
            self.add(TEXT(self.lang, "now" if self.green else "steady"), self.press, style=discord.ButtonStyle.success if self.green else discord.ButtonStyle.danger)

    async def press(self, interaction: discord.Interaction) -> None:
        if not self.green:
            await self.end(interaction, 0, TEXT(self.lang, "early"))
            return
        # The time that Discord gave the click, so a slow connection of the bot doesn't count.
        ms = max(1, int((discord.utils.snowflake_time(interaction.id).timestamp() - self.green) * 1000))
        await self.end(interaction, 60 if ms < 900 else 35 if ms < 1600 else 15, TEXT(self.lang, "speed", ms=ms))

    async def play(self) -> None:
        await asyncio.sleep(_rng.uniform(2, 6))
        if self.over:
            return
        self.green = time.time()
        self.draw()
        with literal(), contextlib.suppress(discord.HTTPException):
            await self.first.edit_original_response(embed=self.card(self.text()), view=self)
        await asyncio.sleep(8)
        await self.end(None, 0, TEXT(self.lang, "late"))


class Sequence(ArcadeGame):
    title = "sequence"
    SIGNS = ("🍎", "🍋", "🍇", "🥝", "🫐")

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.order, self.done, self.hidden = [_rng.choice(self.SIGNS) for _ in range(6)], 0, False

    def text(self) -> str:
        return TEXT(self.lang, "repeat", done=self.done, all=len(self.order)) if self.hidden else TEXT(self.lang, "learn", row=" ".join(self.order))

    def draw(self) -> None:
        self.clear_items()
        for sign in self.SIGNS if self.hidden and not self.over else ():
            self.add(None, lambda i, sign=sign: self.press(i, sign), emoji=sign)

    async def press(self, interaction: discord.Interaction, sign: str) -> None:
        if self.over:
            return
        if self.order[self.done] != sign:
            await self.end(interaction, 0, TEXT(self.lang, "was", row=" ".join(self.order)))
            return
        self.done += 1
        await (self.end(interaction, 50, "") if self.done == len(self.order) else self.go_on(interaction))

    async def play(self) -> None:
        await asyncio.sleep(5)
        self.hidden = True
        self.draw()
        with literal(), contextlib.suppress(discord.HTTPException):
            await self.first.edit_original_response(embed=self.card(self.text()), view=self)


class TwentyOne(ArcadeGame):
    title = "twentyone"
    PRIZE = 40   # for a game without coins

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.deck = CARD_RANKS * 8
        _rng.shuffle(self.deck)
        self.mine, self.theirs = [self.deck.pop(), self.deck.pop()], [self.deck.pop(), self.deck.pop()]

    def table(self, show: bool) -> str:
        theirs = f"{' '.join(self.theirs)}  = **{hand_value(self.theirs)}**" if show else f"{self.theirs[0]} 🂠"
        return f"**{TEXT(self.lang, 'you')}**  {' '.join(self.mine)}  = **{hand_value(self.mine)}**\n**{TEXT(self.lang, 'bot')}**  {theirs}"

    def text(self) -> str:
        return f"{TEXT(self.lang, 'aim')}\n\n{self.table(False)}"

    def draw(self) -> None:
        self.clear_items()
        if not self.over:
            self.add(TEXT(self.lang, "card"), self.more, emoji="➕", style=discord.ButtonStyle.primary)
            self.add(TEXT(self.lang, "stop"), self.enough, emoji="✋")
            if self.coins and len(self.mine) == 2:
                self.add(TEXT(self.lang, "double"), self.double, emoji="💰", style=discord.ButtonStyle.success)

    async def more(self, interaction: discord.Interaction) -> None:
        if self.over:
            return
        self.mine.append(self.deck.pop())
        await (self.enough(interaction) if hand_value(self.mine) >= 21 else self.go_on(interaction))

    async def double(self, interaction: discord.Interaction) -> None:
        """Twice the coins, one more card, and that's it."""
        if self.over or len(self.mine) != 2:
            return
        gid, uid = self.first.guild_id, self.first.user.id
        if not await self.cog.bot.db.spend(gid, uid, self.coins):
            with literal():
                await interaction.response.send_message(TEXT(self.lang, "poor", n=await self.cog.bot.db.wallet(gid, uid)), ephemeral=True)
            return
        self.coins *= 2
        self.mine.append(self.deck.pop())
        await self.enough(interaction)

    async def enough(self, interaction: discord.Interaction | None) -> None:
        if self.over:
            return
        mine = hand_value(self.mine)
        while mine <= 21 and hand_value(self.theirs) < 17:
            self.theirs.append(self.deck.pop())
        theirs = hand_value(self.theirs)
        won = mine <= 21 and (theirs > 21 or mine > theirs)
        draw = mine <= 21 and mine == theirs
        await self.end(interaction, (self.coins * 2 or self.PRIZE) if won else self.coins if draw else 0, self.table(True), draw)

    async def on_timeout(self) -> None:
        await self.enough(None)


# ---------------------------------------------------------------- cog
Coins = app_commands.Range[int, MIN_COINS]


class ArcadeCog(commands.Cog, name="Minijátékok"):
    """Minijátékok a szerver érméivel."""

    arcade = app_commands.Group(name="arcade", description="Small games with the coins of the server.", guild_only=True)

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot
        self._last: dict[int, float] = {}
        self.open: set[ArcadeGame] = set()

    async def cog_unload(self) -> None:
        """The bot stops: whoever is in the middle of a game gets their coins back."""
        for game in list(self.open):
            if not game.over:
                game.over = True
                with contextlib.suppress(Exception):
                    await self.bot.db.credit(game.first.guild_id, game.first.user.id, game.coins)
        self.open.clear()

    async def ready(self, interaction: discord.Interaction, coins: int = 0) -> str | None:
        """Takes the coins out of the wallet. The language, or None after telling the member what is wrong."""
        db, gid, uid = self.bot.db, interaction.guild_id, interaction.user.id
        lang = await db.get_language(gid)
        left = COOLDOWN - (time.monotonic() - self._last.get(uid, -COOLDOWN))
        problem = TEXT(lang, "wait", s=f"{left:.1f}") if left > 0 else ""
        if not problem and coins:
            if not MIN_COINS <= coins <= MAX_COINS:
                problem = TEXT(lang, "maximum", low=MIN_COINS, high=MAX_COINS)
        if not problem and coins and not await db.spend(gid, uid, coins):
            problem = TEXT(lang, "poor", n=await db.wallet(gid, uid))
        if problem:
            with literal():
                await interaction.response.send_message(problem, ephemeral=True)
            return None
        if len(self._last) > 5000:
            self._last.clear()
        self._last[uid] = time.monotonic()
        return lang

    async def pay(self, guild_id: int, user_id: int, coins: int, prize: int) -> int:
        """Store the game and give the prize. A game without coins pays only as far as today's limit allows. Returns what was paid."""
        paid = prize
        if coins:
            if prize > 0:
                await self.bot.db.credit(guild_id, user_id, prize)
        elif prize > 0:
            async with eco.change(self.bot.db, guild_id, user_id) as data:
                today, have = _today(), earned(data)
                paid = max(0, min(prize, DAILY_COINS - have))
                if paid:
                    await self.bot.db.credit(guild_id, user_id, paid)
                    data["arcade"] = {"day": today, "coins": have + paid}
        await self.bot.db.record_arcade(guild_id, user_id, coins, prize if coins else paid, prize > coins)
        await eco.progress(self.bot.db, guild_id, user_id, "arcade")
        return paid

    async def result(self, interaction: discord.Interaction, lang: str, title: str, note: str, coins: int, prize: int, draw: bool = False) -> discord.Embed:
        paid = await self.pay(interaction.guild_id, interaction.user.id, coins, prize)
        if coins:
            end = TEXT(lang, "won", n=paid - coins) if paid > coins else TEXT(lang, "back") if paid == coins else TEXT(lang, "lost", n=coins - paid)
        else:
            end = TEXT(lang, "draw") if draw else TEXT(lang, "won", n=paid) if paid else TEXT(lang, "cap", n=DAILY_COINS) if prize else TEXT(lang, "nothing")
        color = Config.COLOR_WARNING if draw or coins and paid == coins else Config.COLOR_SUCCESS if prize > coins else Config.COLOR_ERROR if coins else Config.COLOR_INFO
        embed = discord.Embed(title=TEXT(lang, "t_" + title), description=f"{note}\n\n{end}".strip(), color=color)
        embed.set_footer(text=TEXT(lang, "foot", wallet=await self.bot.db.wallet(interaction.guild_id, interaction.user.id)))
        return embed

    async def quick(self, interaction: discord.Interaction, lang: str, title: str, note: str, coins: int, prize: int) -> None:
        embed = await self.result(interaction, lang, title, note, coins, prize)
        with literal():
            await interaction.response.send_message(embed=embed)

    @arcade.command(name="coinflip", description="Guess: heads or tails? A right guess pays 1.95 times your coins.")
    @app_commands.describe(coins="How many coins do you play with?", side="Your guess")
    @app_commands.choices(side=[app_commands.Choice(name="Fej / Heads", value="heads"), app_commands.Choice(name="Írás / Tails", value="tails")])
    async def coinflip(self, interaction: discord.Interaction, coins: Coins, side: app_commands.Choice[str]) -> None:
        lang = await self.ready(interaction, coins)
        if lang is not None:
            landed = _rng.choice(("heads", "tails"))
            await self.quick(interaction, lang, "coinflip", f"## {TEXT(lang, landed)}", coins, int(coins * 1.95) if landed == side.value else 0)

    @arcade.command(name="dice", description="Roll two dice against the bot. The higher sum wins.")
    @app_commands.describe(coins="How many coins do you play with?")
    async def dice(self, interaction: discord.Interaction, coins: Coins) -> None:
        lang = await self.ready(interaction, coins)
        if lang is None:
            return
        mine, theirs = ([_rng.randint(1, 6) for _ in range(2)] for _ in range(2))
        rows = [f"**{who}**  {' '.join('⚀⚁⚂⚃⚄⚅'[n - 1] for n in roll)}  = **{sum(roll)}**" for who, roll in ((TEXT(lang, "you"), mine), (TEXT(lang, "bot"), theirs))]
        await self.quick(interaction, lang, "dice", "\n".join(rows), coins, int(coins * 1.95) if sum(mine) > sum(theirs) else coins if sum(mine) == sum(theirs) else 0)

    @arcade.command(name="reels", description="Three reels: two of a kind give your coins back, three pay 5 to 400 times.")
    @app_commands.describe(coins="How many coins do you play with?")
    async def reels(self, interaction: discord.Interaction, coins: Coins) -> None:
        lang = await self.ready(interaction, coins)
        if lang is not None:
            row = _rng.choices(list(FRUITS), weights=list(FRUITS.values()), k=3)
            await self.quick(interaction, lang, "reels", f"# {' '.join(row)}", coins, int(coins * reels_factor(row)))

    @arcade.command(name="wheel", description="Spin the wheel: red, black, even, odd, 1-18, 19-36 or a number.")
    @app_commands.describe(coins="How many coins do you play with?", guess="red, black, even, odd, 1-18, 19-36 or a number from 0 to 36")
    async def wheel(self, interaction: discord.Interaction, coins: Coins, guess: app_commands.Range[str, 1, 10]) -> None:
        if wheel_factor(guess, 0) is None:   # before anything is taken
            with literal():
                await interaction.response.send_message(TEXT(await self.bot.db.get_language(interaction.guild_id), "where"), ephemeral=True)
            return
        lang = await self.ready(interaction, coins)
        if lang is not None:
            n = _rng.randint(0, 36)
            await self.quick(interaction, lang, "wheel", "# " + TEXT(lang, "landed_on", x=n, dot="🟢" if n == 0 else "🔴" if n in RED else "⚫"), coins, coins * (wheel_factor(guess, n) or 0))

    @arcade.command(name="higherlower", description="Is the next number higher or lower? Every right guess raises the prize.")
    @app_commands.describe(coins="How many coins do you play with?")
    async def higherlower(self, interaction: discord.Interaction, coins: Coins) -> None:
        lang = await self.ready(interaction, coins)
        if lang is not None:
            await HigherLower(self, interaction, lang, coins).begin()

    @arcade.command(name="treasure", description="Find the gems and avoid the stones. Take the prize whenever you want.")
    @app_commands.describe(coins="How many coins do you play with?", stones="How many of the 16 fields hide a stone? More stones, bigger prizes")
    async def treasure(self, interaction: discord.Interaction, coins: Coins, stones: app_commands.Range[int, 1, 10] = 3) -> None:
        lang = await self.ready(interaction, coins)
        if lang is not None:
            await Treasure(self, interaction, lang, coins, stones).begin()

    @arcade.command(name="rocket", description="Fly as high as you can and land before the fuel runs out.")
    @app_commands.describe(coins="How many coins do you play with?")
    async def rocket(self, interaction: discord.Interaction, coins: Coins) -> None:
        lang = await self.ready(interaction, coins)
        if lang is not None:
            game = Rocket(self, interaction, lang, coins)
            await game.begin()
            await game.fly()

    @arcade.command(name="twentyone", description="Card game: get closer to 21 than the bot.")
    @app_commands.describe(coins="How many coins do you play with?")
    async def twentyone_command(self, interaction: discord.Interaction, coins: Coins) -> None:
        await self.twentyone(interaction, coins)

    @arcade.command(name="reflex", description="Press the button the moment it turns green. Costs nothing.")
    async def reflex(self, interaction: discord.Interaction) -> None:
        lang = await self.ready(interaction)
        if lang is not None:
            game = Reflex(self, interaction, lang)
            await game.begin()
            await game.play()

    @arcade.command(name="sequence", description="Remember the order of the fruits and repeat it. Costs nothing.")
    async def sequence(self, interaction: discord.Interaction) -> None:
        lang = await self.ready(interaction)
        if lang is not None:
            game = Sequence(self, interaction, lang)
            await game.begin()
            await game.play()

    @arcade.command(name="stats", description="How many games somebody played and won.")
    @app_commands.describe(member="Whose games?")
    async def stats(self, interaction: discord.Interaction, member: discord.User | None = None) -> None:
        target, lang, gid = member or interaction.user, await self.bot.db.get_language(interaction.guild_id), interaction.guild_id
        row = await self.bot.db.fetch_one("SELECT * FROM arcade_stats WHERE guild_id = ? AND user_id = ?", (gid, target.id)) or {}
        games, wins = row.get("games") or 0, row.get("wins") or 0
        text = TEXT(lang, "body", games=games, wins=wins, rate=round(100 * wins / games) if games else 0, used=row.get("wagered") or 0, profit=row.get("profit") or 0, best=row.get("biggest_win") or 0)
        with literal():
            await interaction.response.send_message(embed=discord.Embed(title=TEXT(lang, "stats", name=target.display_name), description=text, color=Config.COLOR_INFO))

    async def twentyone(self, interaction: discord.Interaction, coins: int = 0) -> None:
        """/arcade twentyone, and /game twentyone (that command is in games.py), where coins are optional."""
        lang = await self.ready(interaction, coins)
        if lang is not None:
            await TwentyOne(self, interaction, lang, coins).begin()


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(ArcadeCog(bot))
