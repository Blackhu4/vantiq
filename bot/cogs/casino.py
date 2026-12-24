"""
Casino: slots, blackjack, roulette, crash, coinflip and per-user stats.
Bets come out of the economy wallet atomically (Database.spend) before the game starts,
so a crash or double-click can never create money. Premium guilds have no upper bet limit.
"""

from __future__ import annotations

import asyncio
import contextlib
import random
import time

import discord
from discord import app_commands
from discord.ext import commands

from bot.core.bot import CommunityBot
from bot.core.i18n import t
from bot.core.reply_language import literal
from bot.core.texts import speaker
from bot.services import economy as eco
from config import Config

MIN_BET = 10
FREE_MAX_BET = 50_000   # Premium: no limit but the wallet
COOLDOWN = 3.0
_rng = random.SystemRandom()

# ---------------------------------------------------------------- pure game logic
SLOT_WEIGHTS = {"🍒": 30, "🍋": 25, "🍇": 20, "🔔": 13, "💎": 8, "7️⃣": 4}
SLOT_TRIPLE = {"🍒": 5, "🍋": 8, "🍇": 12, "🔔": 25, "💎": 80, "7️⃣": 400}  # RTP ≈ 96.95%


def slot_multiplier(reels: list[str]) -> float:
    a, b, c = reels
    if a == b == c:
        return SLOT_TRIPLE[a]
    return 1.0 if (a == b or b == c or a == c) else 0.0


def spin_slots() -> list[str]:
    return _rng.choices(list(SLOT_WEIGHTS), weights=list(SLOT_WEIGHTS.values()), k=3)


RED = {1, 3, 5, 7, 9, 12, 14, 16, 18, 19, 21, 23, 25, 27, 30, 32, 34, 36}


def roulette_payout(bet: str, n: int) -> int | None:
    """Multiplier for a roulette bet on number n, or None for an invalid bet string."""
    bet = bet.strip().lower()
    groups = {
        ("red", "piros"): n in RED, ("black", "fekete"): n != 0 and n not in RED,
        ("even", "páros", "paros"): n != 0 and n % 2 == 0, ("odd", "páratlan", "paratlan"): n % 2 == 1,
        ("1-18",): 1 <= n <= 18, ("19-36",): 19 <= n <= 36,
    }
    for names, hit in groups.items():
        if bet in names:
            return 2 if hit else 0
    if bet.isdigit() and 0 <= int(bet) <= 36:
        return 36 if int(bet) == n else 0
    return None


CARD_RANKS = ["A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K"]


def hand_value(cards: list[str]) -> int:
    total = sum(11 if c == "A" else 10 if c in "JQK" or c == "10" else int(c) for c in cards)
    aces = cards.count("A")
    while total > 21 and aces:
        total -= 10
        aces -= 1
    return total


def crash_point() -> float:
    """Provably house-edged (3%) crash multiplier, at least 1.00x."""
    return max(1.0, round(0.97 / (1.0 - _rng.random()), 2))


# ---------------------------------------------------------------- views
class BlackjackView(discord.ui.View):
    def __init__(self, cog: CasinoCog, interaction: discord.Interaction, bet: int, lang: str) -> None:
        super().__init__(timeout=120)
        self.cog, self.user, self.guild_id, self.bet, self.lang = cog, interaction.user, interaction.guild_id, bet, lang
        self.deck = CARD_RANKS * 4 * 2
        _rng.shuffle(self.deck)
        self.player = [self.deck.pop(), self.deck.pop()]
        self.dealer = [self.deck.pop(), self.deck.pop()]
        self.finished = False
        for item, key in ((self.hit, "bj_hit"), (self.stand, "bj_stand"), (self.double, "bj_double")):
            item.label = t(lang, key)

    def embed(self, result: str = "", reveal: bool = False) -> discord.Embed:
        dealer = " ".join(self.dealer) if reveal else f"{self.dealer[0]} 🂠"
        dval = hand_value(self.dealer) if reveal else "?"
        e = discord.Embed(title=t(self.lang, "bj_title"), color=Config.COLOR_PRIMARY, description=result or None)
        e.add_field(name=f"{t(self.lang, 'bj_you')} ({hand_value(self.player)})", value=" ".join(self.player))
        e.add_field(name=f"{t(self.lang, 'bj_dealer')} ({dval})", value=dealer)
        e.set_footer(text=f"Bet: {self.bet:,} 🪙")
        return e

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user.id:
            await interaction.response.send_message(t(self.lang, "not_yours"), ephemeral=True)
            return False
        return True

    async def settle(self, interaction: discord.Interaction) -> None:
        self.finished = True
        self.stop()
        p = hand_value(self.player)
        if p > 21:
            payout, msg = 0, t(self.lang, "bj_bust")
        else:
            while hand_value(self.dealer) < 17:
                self.dealer.append(self.deck.pop())
            d = hand_value(self.dealer)
            payout = self.bet * 2 if d > 21 or p > d else self.bet if p == d else 0
        if payout > self.bet:
            msg = t(self.lang, "won", amount=payout - self.bet)
        elif payout == self.bet:
            msg = t(self.lang, "push")
        elif p <= 21:
            msg = t(self.lang, "lost", amount=self.bet)
        await self.cog.finish(self.guild_id, self.user.id, self.bet, payout)
        await interaction.response.edit_message(embed=self.embed(msg, reveal=True), view=None)

    @discord.ui.button(style=discord.ButtonStyle.primary, emoji="➕")
    async def hit(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        self.player.append(self.deck.pop())
        self.double.disabled = True
        if hand_value(self.player) >= 21:
            await self.settle(interaction)
        else:
            await interaction.response.edit_message(embed=self.embed(), view=self)

    @discord.ui.button(style=discord.ButtonStyle.secondary, emoji="✋")
    async def stand(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await self.settle(interaction)

    @discord.ui.button(style=discord.ButtonStyle.success, emoji="💰")
    async def double(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        if not await self.cog.bot.db.spend(self.guild_id, self.user.id, self.bet):
            wallet = await self.cog.bot.db.wallet(self.guild_id, self.user.id)
            await interaction.response.send_message(t(self.lang, "no_money", wallet=wallet), ephemeral=True)
            return
        self.bet *= 2
        self.player.append(self.deck.pop())
        await self.settle(interaction)

    async def on_timeout(self) -> None:
        if not self.finished:  # auto-stand so the bet is never lost to a timeout
            self.finished = True
            p = hand_value(self.player)
            while p <= 21 and hand_value(self.dealer) < 17:
                self.dealer.append(self.deck.pop())
            d = hand_value(self.dealer)
            payout = 0 if p > 21 else self.bet * 2 if d > 21 or p > d else self.bet if p == d else 0
            await self.cog.finish(self.guild_id, self.user.id, self.bet, payout)


class CrashView(discord.ui.View):
    def __init__(self, user_id: int, lang: str) -> None:
        super().__init__(timeout=90)
        self.user_id, self.lang = user_id, lang
        self.cashed = asyncio.Event()
        self.cashout.label = t(lang, "crash_cashout")

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(t(self.lang, "not_yours"), ephemeral=True)
            return False
        return True

    @discord.ui.button(style=discord.ButtonStyle.success, emoji="🪂")
    async def cashout(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.cashed.set()
        button.disabled = True
        await interaction.response.defer()


GAME = speaker({
    "you": ("You", "Te", "Du", "あなた"), "bot": ("Bot", "Bot", "Bot", "ボット"), "dice": ("Dice", "Kockadobás", "Würfel", "サイコロ"),
    "hl": ("Higher or lower", "Nagyobb vagy kisebb", "Höher oder tiefer", "ハイ＆ロー"), "mines": ("Mines", "Aknakereső", "Minen", "マイン"),
    "higher": ("Higher", "Nagyobb", "Höher", "ハイ"), "lower": ("Lower", "Kisebb", "Tiefer", "ロー"), "take": ("Take {n:,}", "Kiveszem: {n:,}", "{n:,} nehmen", "{n:,} を受け取る"),
    "card": ("The card: **{card}**\nPrize now: **{n:,}** 🪙", "A lap: **{card}**\nA nyeremény most: **{n:,}** 🪙", "Die Karte: **{card}**\nGewinn jetzt: **{n:,}** 🪙", "カード：**{card}**\n現在の賞金：**{n:,}** 🪙"),
    "last": ("The next card was **{card}**.", "A következő lap: **{card}**.", "Die nächste Karte war **{card}**.", "次のカードは **{card}** でした。"),
    "field": ("{m} mines in 16 fields\nPrize now: **{n:,}** 🪙", "{m} akna 16 mezőn\nA nyeremény most: **{n:,}** 🪙", "{m} Minen auf 16 Feldern\nGewinn jetzt: **{n:,}** 🪙", "16マスに地雷 {m} 個\n現在の賞金：**{n:,}** 🪙"),
    "boom": ("That was a mine.", "Ez akna volt.", "Das war eine Mine.", "地雷でした。"), "own": ("This is somebody else's game.", "Ez valaki más játéka.", "Das ist das Spiel von jemand anderem.", "ほかの人のゲームです。"),
})
EDGE = 0.96   # what the house leaves of the fair prize


class StepGame(discord.ui.View):
    """A game in steps: every step raises the prize, one mistake loses it, and doing nothing takes the prize."""
    title = ""

    def __init__(self, cog: CasinoCog, interaction: discord.Interaction, bet: int, lang: str) -> None:
        super().__init__(timeout=90)
        self.cog, self.first, self.bet, self.lang, self.factor, self.steps, self.over = cog, interaction, bet, lang, 1.0, 0, False

    @property
    def prize(self) -> int:
        return int(self.bet * self.factor)

    def text(self) -> str:
        raise NotImplementedError

    def draw(self) -> None:
        raise NotImplementedError

    @staticmethod
    async def begin(game: StepGame) -> None:
        game.draw()
        with literal():
            await game.first.response.send_message(embed=discord.Embed(title=GAME(game.lang, game.title), description=game.text(), color=Config.COLOR_PRIMARY), view=game)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.first.user.id:
            return True
        await interaction.response.send_message(GAME(self.lang, "own"), ephemeral=True)
        return False

    def add(self, label: str | None, press, *, emoji: str | None = None, style=discord.ButtonStyle.secondary, off: bool = False, row: int | None = None) -> None:
        item: discord.ui.Button = discord.ui.Button(label=label, emoji=emoji, style=style, disabled=off, row=row)
        item.callback = press
        self.add_item(item)

    async def go_on(self, interaction: discord.Interaction) -> None:
        self.draw()
        with literal():
            await interaction.response.edit_message(embed=discord.Embed(title=GAME(self.lang, self.title), description=self.text(), color=Config.COLOR_PRIMARY), view=self)

    async def end(self, interaction: discord.Interaction | None, payout: int, note: str) -> None:
        if self.over:
            return
        self.over = True
        self.stop()
        await self.cog.finish(self.first.guild_id, self.first.user.id, self.bet, payout)
        self.draw()
        result, color = self.cog._result(self.lang, self.bet, payout)
        card = await self.cog._footer(discord.Embed(title=GAME(self.lang, self.title), description=f"{note}\n{result}".strip(), color=color), self.lang, self.first)
        view = self if self.children else None
        with literal(), contextlib.suppress(discord.HTTPException):
            if interaction:
                await interaction.response.edit_message(embed=card, view=view)
            else:
                await self.first.edit_original_response(embed=card, view=view)

    async def take(self, interaction: discord.Interaction) -> None:
        await self.end(interaction, self.prize, "")

    async def on_timeout(self) -> None:
        await self.end(None, self.prize, "")


CARDS = ("2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K", "A")


class HigherLower(StepGame):
    title = "hl"

    def __init__(self, *args) -> None:
        super().__init__(*args)
        self.card = _rng.randrange(2, 11)

    def text(self) -> str:
        return GAME(self.lang, "card", card=CARDS[self.card], n=self.prize)

    def draw(self) -> None:
        self.clear_items()
        if self.over:
            return
        self.add(GAME(self.lang, "higher"), lambda i: self.guess(i, True), emoji="🔼", off=self.card == 12)
        self.add(GAME(self.lang, "lower"), lambda i: self.guess(i, False), emoji="🔽", off=self.card == 0)
        self.add(GAME(self.lang, "take", n=self.prize), self.take, style=discord.ButtonStyle.success, off=not self.steps)

    async def guess(self, interaction: discord.Interaction, up: bool) -> None:
        if self.over:
            return
        chance = (12 - self.card if up else self.card) / 12
        following = _rng.choice([n for n in range(13) if n != self.card])
        right = (following > self.card) == up
        self.card = following
        if not right:
            await self.end(interaction, 0, GAME(self.lang, "last", card=CARDS[following]))
            return
        self.steps, self.factor = self.steps + 1, self.factor * EDGE / chance
        await (self.end(interaction, self.prize, GAME(self.lang, "last", card=CARDS[following])) if self.steps >= 10 else self.go_on(interaction))


class Mines(StepGame):
    title = "mines"

    def __init__(self, cog: CasinoCog, interaction: discord.Interaction, bet: int, lang: str, mines: int) -> None:
        super().__init__(cog, interaction, bet, lang)
        self.bombs, self.open = set(_rng.sample(range(16), mines)), set()

    def text(self) -> str:
        return GAME(self.lang, "field", m=len(self.bombs), n=self.prize)

    def draw(self) -> None:
        self.clear_items()
        for n in range(16):
            seen = n in self.open or self.over
            self.add(None if seen else "\u200b", lambda i, n=n: self.dig(i, n), emoji=("💣" if n in self.bombs else "💎") if seen else None, row=n // 4, off=seen,
                     style=discord.ButtonStyle.danger if n in self.open and n in self.bombs else discord.ButtonStyle.success if n in self.open else discord.ButtonStyle.secondary)
        if not self.over:
            self.add(GAME(self.lang, "take", n=self.prize), self.take, style=discord.ButtonStyle.primary, off=not self.open, row=4)

    async def dig(self, interaction: discord.Interaction, field: int) -> None:
        if self.over or field in self.open:
            return
        left = 16 - len(self.open)
        chance = (left - len(self.bombs)) / left
        self.open.add(field)
        if field in self.bombs:
            await self.end(interaction, 0, GAME(self.lang, "boom"))
            return
        self.factor *= (EDGE if len(self.open) == 1 else 1) / chance
        await (self.end(interaction, self.prize, "") if len(self.open) == 16 - len(self.bombs) else self.go_on(interaction))


# ---------------------------------------------------------------- cog
class CasinoCog(commands.Cog, name="Kaszinó"):
    """Szerencsejátékok a szerver gazdaságával."""

    casino = app_commands.Group(name="casino", description="Kaszinó játékok és statisztika", guild_only=True)

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot
        self._last: dict[int, float] = {}

    async def _start(self, interaction: discord.Interaction, bet: int) -> str | None:
        """Validate + take the bet. Returns the guild language, or None after replying with an error."""
        assert interaction.guild_id is not None
        lang = await self.bot.db.get_language(interaction.guild_id)
        wait = COOLDOWN - (time.monotonic() - self._last.get(interaction.user.id, 0))
        if wait > 0:
            await interaction.response.send_message(t(lang, "cooldown", s=f"{wait:.1f}"), ephemeral=True)
            return None
        premium = await self.bot.db.is_premium(interaction.guild_id)
        if bet < MIN_BET or not premium and bet > FREE_MAX_BET:   # Premium: only the wallet is the limit
            key = {"min": MIN_BET} if premium else {"min": MIN_BET, "max": FREE_MAX_BET, "extra": t(lang, "premium_more")}
            await interaction.response.send_message(t(lang, "bet_min" if premium else "bet_range", **key), ephemeral=True)
            return None
        if not await self.bot.db.spend(interaction.guild_id, interaction.user.id, bet):
            wallet = await self.bot.db.wallet(interaction.guild_id, interaction.user.id)
            await interaction.response.send_message(t(lang, "no_money", wallet=wallet), ephemeral=True)
            return None
        self._last[interaction.user.id] = time.monotonic()
        return lang

    async def finish(self, guild_id: int, user_id: int, bet: int, payout: int) -> None:
        if payout:
            await self.bot.db.credit(guild_id, user_id, payout)
        await self.bot.db.record_casino(guild_id, user_id, bet, payout)
        await eco.progress(self.bot.db, guild_id, user_id, "casino")

    def _result(self, lang: str, bet: int, payout: int) -> tuple[str, int]:
        if payout > bet:
            return t(lang, "won", amount=payout - bet), Config.COLOR_SUCCESS
        if payout == bet:
            return t(lang, "push"), Config.COLOR_WARNING
        return t(lang, "lost", amount=bet), Config.COLOR_ERROR

    async def _footer(self, e: discord.Embed, lang: str, interaction: discord.Interaction) -> discord.Embed:
        wallet = await self.bot.db.wallet(interaction.guild_id, interaction.user.id)
        e.set_footer(text=t(lang, "balance_footer", wallet=wallet))
        return e

    @casino.command(name="slots", description="🎰 Nyerőgép - 3 egyforma = nagy nyeremény.")
    @app_commands.guild_only()
    async def slots(self, interaction: discord.Interaction, bet: app_commands.Range[int, 1]) -> None:
        lang = await self._start(interaction, bet)
        if lang is None:
            return
        reels = spin_slots()
        payout = int(bet * slot_multiplier(reels))
        await self.finish(interaction.guild_id, interaction.user.id, bet, payout)
        text, color = self._result(lang, bet, payout)
        e = discord.Embed(title=t(lang, "slots_title"), color=color,
                          description=f"## ┃ {' ┃ '.join(reels)} ┃\n{text}")
        await interaction.response.send_message(embed=await self._footer(e, lang, interaction))

    @casino.command(name="blackjack", description="🃏 Blackjack az osztó ellen.")
    @app_commands.guild_only()
    async def blackjack(self, interaction: discord.Interaction, bet: app_commands.Range[int, 1]) -> None:
        lang = await self._start(interaction, bet)
        if lang is None:
            return
        view = BlackjackView(self, interaction, bet, lang)
        if hand_value(view.player) == 21:  # natural blackjack pays 3:2
            view.finished = True
            view.stop()
            payout = bet + bet * 3 // 2
            await self.finish(interaction.guild_id, interaction.user.id, bet, payout)
            await interaction.response.send_message(
                embed=view.embed(f"{t(lang, 'bj_blackjack')} {t(lang, 'won', amount=payout - bet)}", reveal=True))
            return
        await interaction.response.send_message(embed=view.embed(), view=view)

    @casino.command(name="roulette", description="🎡 Rulett: piros/fekete/páros/páratlan/1-18/19-36 vagy szám.")
    @app_commands.describe(bet="Tét", choice="red, black, even, odd, 1-18, 19-36 vagy 0-36")
    @app_commands.guild_only()
    async def roulette(self, interaction: discord.Interaction, bet: app_commands.Range[int, 1], choice: str) -> None:
        lang = await self.bot.db.get_language(interaction.guild_id)
        if roulette_payout(choice, 0) is None:
            await interaction.response.send_message(t(lang, "roulette_bad"), ephemeral=True)
            return
        if await self._start(interaction, bet) is None:
            return
        n = _rng.randint(0, 36)
        payout = bet * (roulette_payout(choice, n) or 0)
        await self.finish(interaction.guild_id, interaction.user.id, bet, payout)
        text, color = self._result(lang, bet, payout)
        color_emoji = "🟢" if n == 0 else "🔴" if n in RED else "⚫"
        e = discord.Embed(title=t(lang, "roulette_title"), color=color,
                          description=f"{t(lang, 'roulette_landed', n=n, color=color_emoji)}\n{text}")
        await interaction.response.send_message(embed=await self._footer(e, lang, interaction))

    # Was the top-level /cf; lives under /eco games to stay within Discord's 100 global command limit.
    @casino.command(name="coinflip", description="🪙 Érmefeldobás fogadással (1.95x).")
    @app_commands.choices(side=[app_commands.Choice(name="Fej / Heads", value="h"),
                                app_commands.Choice(name="Írás / Tails", value="t")])
    async def coinflip_bet(self, interaction: discord.Interaction, bet: app_commands.Range[int, 1],
                           side: app_commands.Choice[str]) -> None:
        lang = await self._start(interaction, bet)
        if lang is None:
            return
        landed = _rng.choice("ht")
        payout = int(bet * 1.95) if landed == side.value else 0
        await self.finish(interaction.guild_id, interaction.user.id, bet, payout)
        text, color = self._result(lang, bet, payout)
        face = t(lang, "cf_heads" if landed == "h" else "cf_tails")
        e = discord.Embed(title=t(lang, "cf_title"), color=color, description=f"**{face}**!\n{text}")
        await interaction.response.send_message(embed=await self._footer(e, lang, interaction))

    @casino.command(name="crash", description="🚀 Crash: szállj ki, mielőtt a szorzó felrobban.")
    @app_commands.guild_only()
    async def crash(self, interaction: discord.Interaction, bet: app_commands.Range[int, 1]) -> None:
        lang = await self._start(interaction, bet)
        if lang is None:
            return
        point, m = crash_point(), 1.0
        view = CrashView(interaction.user.id, lang)
        e = discord.Embed(title=t(lang, "crash_title"), color=Config.COLOR_PRIMARY,
                          description=t(lang, "crash_running", m=m))
        await interaction.response.send_message(embed=e, view=view)
        msg = await interaction.original_response()
        while True:
            try:
                await asyncio.wait_for(view.cashed.wait(), timeout=1.5)
            except TimeoutError:
                pass
            if view.cashed.is_set():
                break
            m = round(m * 1.12 + 0.03, 2)  # ~1.5s per tick, grows ~12% each
            if m >= point:
                m = point
                break
            e.description = t(lang, "crash_running", m=m)
            try:
                await msg.edit(embed=e, view=view)
            except discord.HTTPException:
                pass
        view.stop()
        payout = int(bet * m) if view.cashed.is_set() and m < point else 0
        await self.finish(interaction.guild_id, interaction.user.id, bet, payout)
        head = t(lang, "crash_out", m=m) if payout else t(lang, "crash_boom", m=point)
        text, e.color = self._result(lang, bet, payout)
        e.description = f"{head}\n{text}"
        await self._footer(e, lang, interaction)
        try:
            await msg.edit(embed=e, view=None)
        except discord.HTTPException:
            pass

    @casino.command(name="dice", description="Roll two dice against the bot. The higher sum wins.")
    @app_commands.guild_only()
    async def dice(self, interaction: discord.Interaction, bet: app_commands.Range[int, 1]) -> None:
        lang = await self._start(interaction, bet)
        if lang is None:
            return
        mine, theirs = ([_rng.randint(1, 6) for _ in range(2)] for _ in range(2))
        payout = int(bet * 1.95) if sum(mine) > sum(theirs) else bet if sum(mine) == sum(theirs) else 0
        await self.finish(interaction.guild_id, interaction.user.id, bet, payout)
        text, color = self._result(lang, bet, payout)
        faces = "⚀⚁⚂⚃⚄⚅"
        rows = [f"**{who}**  {' '.join(faces[n - 1] for n in roll)}  = **{sum(roll)}**" for who, roll in ((GAME(lang, "you"), mine), (GAME(lang, "bot"), theirs))]
        await self._show(interaction, lang, GAME(lang, "dice"), "\n".join(rows) + f"\n{text}", color)

    @casino.command(name="higherlower", description="Is the next card higher or lower? Every right guess raises the prize.")
    @app_commands.guild_only()
    async def higherlower(self, interaction: discord.Interaction, bet: app_commands.Range[int, 1]) -> None:
        lang = await self._start(interaction, bet)
        if lang is not None:
            await StepGame.begin(HigherLower(self, interaction, bet, lang))

    @casino.command(name="mines", description="Open fields and avoid the mines. Take the prize whenever you want.")
    @app_commands.describe(mines="How many of the 16 fields hide a mine? More mines, bigger prizes")
    @app_commands.guild_only()
    async def mines(self, interaction: discord.Interaction, bet: app_commands.Range[int, 1], mines: app_commands.Range[int, 1, 10] = 3) -> None:
        lang = await self._start(interaction, bet)
        if lang is not None:
            await StepGame.begin(Mines(self, interaction, bet, lang, mines))

    async def _show(self, interaction: discord.Interaction, lang: str, title: str, text: str, color: int) -> None:
        with literal():
            await interaction.response.send_message(embed=await self._footer(discord.Embed(title=title, description=text, color=color), lang, interaction))

    @casino.command(name="stats", description="📊 Kaszinó statisztika.")
    async def stats(self, interaction: discord.Interaction, member: discord.User | None = None) -> None:
        target = member or interaction.user
        lang = await self.bot.db.get_language(interaction.guild_id)
        row = await self.bot.db.fetch_one("SELECT * FROM casino_stats WHERE guild_id = ? AND user_id = ?",
                                          (interaction.guild_id, target.id)) or {}
        games = row.get("games", 0)
        e = discord.Embed(title=t(lang, "stats_title", name=target.display_name), color=Config.COLOR_INFO,
                          description=t(lang, "stats_body", games=games, wins=row.get("wins", 0),
                                        rate=round(100 * row.get("wins", 0) / games) if games else 0,
                                        wagered=row.get("wagered", 0), profit=row.get("profit", 0),
                                        biggest=row.get("biggest_win", 0)))
        await interaction.response.send_message(embed=e)


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(CasinoCog(bot))
