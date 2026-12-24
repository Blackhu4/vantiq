"""
/game - free mini games in one command group (the bot is close to Discord's limit of 100 root commands).

Two player games start with a challenge the other member has to accept; without an opponent you play the bot.
Wins are counted per server (/game leaderboard) and pay a few coins, with a daily cap so nobody can farm them.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import random
import time
from typing import Any, Awaitable, Callable

import discord
from discord import app_commands
from discord.ext import commands
from discord.ui import Button, Modal, TextInput, View

from bot.core.bot import CommunityBot
from bot.core.features import running
from bot.core.reply_language import literal
from bot.core.texts import speaker
from bot.services import extras, guess, mini_games as mg
from bot.services.ticket_flow import clean_ids

logger = logging.getLogger("bot.games")
_rng = random.SystemRandom()

REWARDED_WINS_PER_DAY = 10
GAMES = {"tictactoe": ("Tic-tac-toe", "Amőba (3×3)"), "connect4": ("Connect four", "Négyes"), "rps": ("Rock paper scissors", "Kő-papír-olló"),
         "memory": ("Memory", "Memória"), "hangman": ("Hangman", "Akasztófa"), "word": ("Word guess", "Szókitaláló"),
         "number": ("Guess the number", "Számkitaláló"), "trivia": ("Trivia", "Kvíz"), "highlow": ("Higher or lower", "Nagyobb vagy kisebb"),
         "song": ("Guess the song", "Találd ki a számot"), "artist": ("Guess the artist", "Találd ki az előadót")}


def _t(lang: str, en: str, hu: str) -> str:
    return hu if lang == "hu" else en


class GameView(View):
    """Only the players may press the buttons; the message is cleaned up when the time runs out."""

    def __init__(self, cog: "GamesCog", lang: str, players: list[Any], timeout: float = 180) -> None:
        super().__init__(timeout=timeout)
        self.cog, self.lang, self.players = cog, lang, players
        self.message: discord.InteractionMessage | None = None
        self.over = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if any(p.id == interaction.user.id for p in self.players):
            return True
        await interaction.response.send_message(_t(self.lang, "This isn't your game! Start your own with `/game`.",
                                                   "Ez nem a te játékod! Indíts sajátot a `/game` paranccsal."), ephemeral=True)
        return False

    def lock(self) -> None:
        self.over = True
        for item in self.children:
            if hasattr(item, "disabled"):
                item.disabled = True  # type: ignore[attr-defined]
        self.stop()

    async def on_timeout(self) -> None:
        if self.over or not self.message:
            return
        self.lock()
        try:
            await self.message.edit(content=(self.message.content or "") + "\n" + _t(self.lang, "⌛ Time is up.", "⌛ Lejárt az idő."), view=self)
        except discord.HTTPException:
            pass


def pressed(callback: Callable[[discord.Interaction], Awaitable[None]], **kwargs: Any) -> Button:
    button: Button = Button(**kwargs)
    button.callback = callback  # type: ignore[method-assign]
    return button


# ------------------------------------------------------------------ two player games
class DuelView(GameView):
    """Turn handling shared by tic-tac-toe and connect four. players[1] may be the bot."""
    game = ""
    marks = ("❌", "⭕")

    def __init__(self, cog: "GamesCog", lang: str, players: list[Any]) -> None:
        super().__init__(cog, lang, players)
        self.turn = 0
        self.vs_bot = bool(players[1].bot)

    def text(self, result: str = "") -> str:
        head = f"{self.marks[0]} {self.players[0].mention}  -  {self.marks[1]} {self.players[1].mention}"
        return head + "\n" + (result or _t(self.lang, f"Next: {self.marks[self.turn]} {self.players[self.turn].mention}",
                                           f"Következik: {self.marks[self.turn]} {self.players[self.turn].mention}"))

    def outcome(self) -> int | None:  # 0 / 1 = winner index, -1 = draw, None = still playing
        raise NotImplementedError

    def play(self, move: int, who: int) -> bool:
        raise NotImplementedError

    def bot_move(self) -> int:
        raise NotImplementedError

    def refresh(self) -> None:
        raise NotImplementedError

    async def press(self, interaction: discord.Interaction, move: int) -> None:
        if interaction.user.id != self.players[self.turn].id:
            await interaction.response.send_message(_t(self.lang, "It's not your turn.", "Nem te következel."), ephemeral=True)
            return
        if self.over or not self.play(move, self.turn):
            await interaction.response.defer()
            return
        self.turn = 1 - self.turn
        if self.vs_bot and self.outcome() is None:
            self.play(self.bot_move(), 1)
            self.turn = 0
        result, final = self.outcome(), ""
        if result is not None:
            final = _t(self.lang, "🤝 It's a draw!", "🤝 Döntetlen!") if result == -1 else \
                _t(self.lang, f"🏆 {self.players[result].mention} wins!", f"🏆 {self.players[result].mention} nyert!")
            self.lock()
            final += await self.cog.finish(interaction.guild_id, self.game, self.players, result, self.lang)
        self.refresh()
        await interaction.response.edit_message(content=self.text(final), view=self)


class TicTacToe(DuelView):
    game = "tictactoe"

    def __init__(self, cog: "GamesCog", lang: str, players: list[Any]) -> None:
        super().__init__(cog, lang, players)
        self.board = [""] * 9
        for i in range(9):
            self.add_item(pressed(lambda it, i=i: self.press(it, i), label="\u200b", row=i // 3, style=discord.ButtonStyle.secondary))

    def play(self, move: int, who: int) -> bool:
        if self.board[move]:
            return False
        self.board[move] = "XO"[who]
        return True

    def outcome(self) -> int | None:
        result = mg.ttt_winner(self.board)
        return None if result is None else -1 if result == "draw" else "XO".index(result)

    def bot_move(self) -> int:
        return mg.ttt_move(self.board, "O", "X")

    def refresh(self) -> None:
        for value, button in zip(self.board, self.children):
            if value:
                button.label, button.emoji = None, self.marks["XO".index(value)]  # type: ignore[attr-defined]
                button.style = discord.ButtonStyle.primary if value == "X" else discord.ButtonStyle.success  # type: ignore[attr-defined]
                button.disabled = True  # type: ignore[attr-defined]


class ConnectFour(DuelView):
    game = "connect4"
    marks = ("🔴", "🟡")

    def __init__(self, cog: "GamesCog", lang: str, players: list[Any]) -> None:
        super().__init__(cog, lang, players)
        self.board = [[""] * mg.C4_COLS for _ in range(mg.C4_ROWS)]
        for c in range(mg.C4_COLS):
            self.add_item(pressed(lambda it, c=c: self.press(it, c), label=str(c + 1), row=c // 4, style=discord.ButtonStyle.secondary))

    def play(self, move: int, who: int) -> bool:
        return mg.c4_drop(self.board, move, self.marks[who]) is not None

    def outcome(self) -> int | None:
        result = mg.c4_winner(self.board)
        return None if result is None else -1 if result == "draw" else self.marks.index(result)

    def bot_move(self) -> int:
        return mg.c4_move(self.board, self.marks[1], self.marks[0])

    def refresh(self) -> None:
        for c, button in enumerate(self.children):
            button.disabled = self.over or bool(self.board[0][c])  # type: ignore[attr-defined]

    def text(self, result: str = "") -> str:
        grid = "\n".join("".join(cell or "⚫" for cell in row) for row in self.board)
        return f"{super().text(result)}\n{grid}\n1️⃣2️⃣3️⃣4️⃣5️⃣6️⃣7️⃣"


class RockPaperScissors(GameView):
    def __init__(self, cog: "GamesCog", lang: str, players: list[Any]) -> None:
        super().__init__(cog, lang, players)
        self.picks: dict[int, str] = {players[1].id: _rng.choice(list(mg.RPS))} if players[1].bot else {}
        for key, emoji in mg.RPS.items():
            self.add_item(pressed(lambda it, key=key: self.pick(it, key), emoji=emoji, style=discord.ButtonStyle.secondary))

    def text(self, result: str = "") -> str:
        ready = " ".join(f"✅ {p.mention}" for p in self.players if p.id in self.picks and not p.bot)
        return f"🪨📄✂️ {self.players[0].mention} - {self.players[1].mention}\n" + (result or ready or _t(
            self.lang, "Choose in secret with the buttons.", "Válasszatok titokban a gombokkal."))

    async def pick(self, interaction: discord.Interaction, key: str) -> None:
        if interaction.user.id in self.picks:
            await interaction.response.send_message(_t(self.lang, "You have already chosen.", "Már választottál."), ephemeral=True)
            return
        self.picks[interaction.user.id] = key
        final = ""
        if len(self.picks) == 2:
            a, b = (self.picks[p.id] for p in self.players)
            result = {1: 0, -1: 1, 0: -1}[mg.rps_result(a, b)]
            final = f"{mg.RPS[a]} - {mg.RPS[b]}\n" + (_t(self.lang, "🤝 It's a draw!", "🤝 Döntetlen!") if result == -1 else _t(
                self.lang, f"🏆 {self.players[result].mention} wins!", f"🏆 {self.players[result].mention} nyert!"))
            self.lock()
            final += await self.cog.finish(interaction.guild_id, "rps", self.players, result, self.lang)
        await interaction.response.edit_message(content=self.text(final), view=self)


class Challenge(GameView):
    def __init__(self, cog: "GamesCog", lang: str, players: list[Any], factory: type[GameView]) -> None:
        super().__init__(cog, lang, [players[1]], timeout=120)
        self.pair, self.factory = players, factory
        self.add_item(pressed(self.accept, label=_t(lang, "Accept", "Elfogadom"), emoji="⚔️", style=discord.ButtonStyle.success))
        self.add_item(pressed(self.decline, label=_t(lang, "Decline", "Nem most"), style=discord.ButtonStyle.secondary))

    async def accept(self, interaction: discord.Interaction) -> None:
        self.over = True
        self.stop()
        game = self.factory(self.cog, self.lang, self.pair)
        await interaction.response.edit_message(content=game.text(), view=game)  # type: ignore[attr-defined]
        game.message = await interaction.original_response()

    async def decline(self, interaction: discord.Interaction) -> None:
        self.lock()
        await interaction.response.edit_message(content=_t(self.lang, "The challenge was declined.", "A kihívást elutasították."), view=None)


# ------------------------------------------------------------------ single player games
class Memory(GameView):
    ICONS = "🍎 🚗 🐶 🎸 🌙 ⚽ 🍕 🎁 🦊 🌵".split()

    def __init__(self, cog: "GamesCog", lang: str, user: Any) -> None:
        super().__init__(cog, lang, [user], timeout=300)
        self.cards = _rng.sample(self.ICONS, 8) * 2
        _rng.shuffle(self.cards)
        self.found: set[int] = set()
        self.open: list[int] = []
        self.moves = 0
        for i in range(16):
            self.add_item(pressed(lambda it, i=i: self.flip(it, i), emoji="❔", row=i // 4, style=discord.ButtonStyle.secondary))

    def text(self, result: str = "") -> str:
        return _t(self.lang, f"🧠 **Memory** - pairs: {len(self.found) // 2}/8 · moves: {self.moves}",
                  f"🧠 **Memória** - párok: {len(self.found) // 2}/8 · lépések: {self.moves}") + (f"\n{result}" if result else "")

    async def flip(self, interaction: discord.Interaction, i: int) -> None:
        if len(self.open) == 2:   # the last pair did not match: turn it back now
            self.open = []
        if i in self.found or i in self.open:
            await interaction.response.defer()
            return
        self.open.append(i)
        final = ""
        if len(self.open) == 2:
            self.moves += 1
            if self.cards[self.open[0]] == self.cards[self.open[1]]:
                self.found.update(self.open)
                self.open = []
                if len(self.found) == 16:
                    self.lock()
                    final = _t(self.lang, f"🏆 Done in {self.moves} moves!", f"🏆 Kész, {self.moves} lépésből!")
                    final += await self.cog.finish(interaction.guild_id, "memory", self.players, 0, self.lang)
        for n, button in enumerate(self.children):
            shown = n in self.found or n in self.open
            button.emoji = self.cards[n] if shown else "❔"  # type: ignore[attr-defined]
            button.style = discord.ButtonStyle.success if n in self.found else discord.ButtonStyle.primary if shown else discord.ButtonStyle.secondary  # type: ignore[attr-defined]
        await interaction.response.edit_message(content=self.text(final), view=self)


class GuessModal(Modal):
    def __init__(self, view: "GuessGame", label: str, length: tuple[int, int]) -> None:
        super().__init__(title=_t(view.lang, "Your guess", "A tipped"), timeout=300)
        self.view = view
        self.field = TextInput(label=label[:45], min_length=length[0], max_length=length[1])
        self.add_item(self.field)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if self.view.over:
            await interaction.response.defer()
            return
        await self.view.guess(interaction, self.field.value.strip().lower())


class GuessGame(GameView):
    """Hangman, word guess and number guess: one button that opens a small form."""
    game = ""

    def __init__(self, cog: "GamesCog", lang: str, user: Any) -> None:
        super().__init__(cog, lang, [user], timeout=600)
        self.add_item(pressed(self.ask, label=_t(lang, "Guess", "Tippelek"), emoji="⌨️", style=discord.ButtonStyle.primary))

    def modal(self) -> GuessModal:
        raise NotImplementedError

    def text(self, result: str = "") -> str:
        raise NotImplementedError

    async def ask(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(self.modal())

    async def guess(self, interaction: discord.Interaction, value: str) -> None:
        raise NotImplementedError

    async def wrong_input(self, interaction: discord.Interaction, en: str, hu: str) -> None:
        await interaction.response.send_message(_t(self.lang, en, hu), ephemeral=True)

    async def update(self, interaction: discord.Interaction, won: bool | None, answer: str = "") -> None:
        final = ""
        if won is not None:
            self.lock()
            final = _t(self.lang, "🏆 You got it!", "🏆 Eltaláltad!") if won else _t(
                self.lang, f"💀 Out of tries. The answer was **{answer}**.", f"💀 Elfogytak a próbák. A megoldás: **{answer}**.")
            final += await self.cog.finish(interaction.guild_id, self.game, self.players, 0 if won else 1, self.lang)
        await interaction.response.edit_message(content=self.text(final), view=self)


class Hangman(GuessGame):
    game = "hangman"
    LIVES = 7

    def __init__(self, cog: "GamesCog", lang: str, user: Any) -> None:
        super().__init__(cog, lang, user)
        self.word = _rng.choice(mg.HANGMAN["hu" if lang == "hu" else "en"])
        self.tried: list[str] = []

    @property
    def lives(self) -> int:
        return self.LIVES - sum(t not in self.word if len(t) == 1 else t != self.word for t in self.tried)

    def modal(self) -> GuessModal:
        return GuessModal(self, _t(self.lang, "A letter or the whole word", "Egy betű vagy az egész szó"), (1, 30))

    def text(self, result: str = "") -> str:
        shown = " ".join(c.upper() if c in self.tried or self.over else "＿" for c in self.word)
        wrong = ", ".join(t for t in self.tried if t not in self.word)
        return (f"🪢 **{_t(self.lang, 'Hangman', 'Akasztófa')}**  {'❤️' * self.lives}{'🖤' * (self.LIVES - self.lives)}\n`{shown}`"
                + (f"\n❌ {discord.utils.escape_markdown(wrong)[:300]}" if wrong else "") + (f"\n{result}" if result else ""))

    async def guess(self, interaction: discord.Interaction, value: str) -> None:
        if not value.isalpha():
            return await self.wrong_input(interaction, "Letters only, please.", "Csak betűket írj.")
        if value in self.tried:
            return await self.wrong_input(interaction, "You already tried that.", "Ezt már próbáltad.")
        self.tried.append(value)
        won = value == self.word or all(c in self.tried for c in self.word)
        await self.update(interaction, True if won else False if self.lives <= 0 else None, self.word)


class WordGuess(GuessGame):
    game = "word"
    TRIES = 6

    def __init__(self, cog: "GamesCog", lang: str, user: Any) -> None:
        super().__init__(cog, lang, user)
        self.word = _rng.choice(mg.WORDS5["hu" if lang == "hu" else "en"])
        self.rows: list[str] = []

    def modal(self) -> GuessModal:
        return GuessModal(self, _t(self.lang, "A five letter word", "Egy ötbetűs szó"), (5, 5))

    def text(self, result: str = "") -> str:
        rows = [f"{mg.word_marks(self.word, r)}  `{r.upper()}`" for r in self.rows] + ["⬜⬜⬜⬜⬜"] * (self.TRIES - len(self.rows))
        return (_t(self.lang, "🔤 **Word guess** - 🟩 right place, 🟨 other place", "🔤 **Szókitaláló** - 🟩 jó helyen, 🟨 máshol")
                + "\n" + "\n".join(rows) + (f"\n{result}" if result else ""))

    async def guess(self, interaction: discord.Interaction, value: str) -> None:
        if len(value) != 5 or not value.isalpha():
            return await self.wrong_input(interaction, "Write exactly five letters.", "Pontosan öt betűt írj.")
        self.rows.append(value)
        await self.update(interaction, True if value == self.word else False if len(self.rows) >= self.TRIES else None, self.word)


class NumberGuess(GuessGame):
    game = "number"
    TRIES = 7

    def __init__(self, cog: "GamesCog", lang: str, user: Any) -> None:
        super().__init__(cog, lang, user)
        self.secret = _rng.randint(1, 100)
        self.tips: list[int] = []

    def modal(self) -> GuessModal:
        return GuessModal(self, _t(self.lang, "A number from 1 to 100", "Egy szám 1 és 100 között"), (1, 3))

    def text(self, result: str = "") -> str:
        rows = [f"**{n}** " + ("🎯" if n == self.secret else _t(self.lang, "⬆️ higher", "⬆️ nagyobb") if n < self.secret
                               else _t(self.lang, "⬇️ lower", "⬇️ kisebb")) for n in self.tips]
        return (_t(self.lang, f"🔢 I'm thinking of a number from 1 to 100. Tries left: {self.TRIES - len(self.tips)}",
                   f"🔢 Gondoltam egy számra 1 és 100 között. Hátralévő próbák: {self.TRIES - len(self.tips)}")
                + ("\n" + "\n".join(rows) if rows else "") + (f"\n{result}" if result else ""))

    async def guess(self, interaction: discord.Interaction, value: str) -> None:
        if not value.isdecimal() or not 1 <= int(value) <= 100:
            return await self.wrong_input(interaction, "Write a number from 1 to 100.", "1 és 100 közötti számot írj.")
        self.tips.append(int(value))
        await self.update(interaction, True if int(value) == self.secret else False if len(self.tips) >= self.TRIES else None, str(self.secret))


class HighLow(GameView):
    GOAL = 7

    def __init__(self, cog: "GamesCog", lang: str, user: Any) -> None:
        super().__init__(cog, lang, [user])
        self.card, self.streak = _rng.randint(1, 13), 0
        self.add_item(pressed(lambda it: self.pick(it, 1), label=_t(lang, "Higher", "Nagyobb"), emoji="⬆️", style=discord.ButtonStyle.success))
        self.add_item(pressed(lambda it: self.pick(it, -1), label=_t(lang, "Lower", "Kisebb"), emoji="⬇️", style=discord.ButtonStyle.danger))

    @staticmethod
    def name(card: int) -> str:
        return {1: "A", 11: "J", 12: "Q", 13: "K"}.get(card, str(card))

    def text(self, result: str = "") -> str:
        return _t(self.lang, f"🂠 Card: **{self.name(self.card)}** · streak: {self.streak}/{self.GOAL}",
                  f"🂠 Lap: **{self.name(self.card)}** · sorozat: {self.streak}/{self.GOAL}") + (f"\n{result}" if result else "")

    async def pick(self, interaction: discord.Interaction, way: int) -> None:
        old = self.card
        self.card = _rng.choice([c for c in range(1, 14) if c != old])
        right, final = (self.card > old) == (way > 0), ""
        self.streak += right
        if not right or self.streak >= self.GOAL:
            self.lock()
            final = _t(self.lang, "🏆 Seven in a row!", "🏆 Hét egymás után!") if right else _t(self.lang, "💥 Wrong this time.", "💥 Ez most nem jött be.")
            final += await self.cog.finish(interaction.guild_id, "highlow", self.players, 0 if right else 1, self.lang)
        await interaction.response.edit_message(content=self.text(final), view=self)


class Trivia(GameView):
    def __init__(self, cog: "GamesCog", lang: str, user: Any) -> None:
        super().__init__(cog, lang, [user], timeout=45)
        en, hu = _rng.choice(mg.TRIVIA)
        self.question, self.right, wrong = hu if lang == "hu" else en
        self.options = [self.right, *wrong]
        _rng.shuffle(self.options)
        for i, option in enumerate(self.options):
            self.add_item(pressed(lambda it, i=i: self.pick(it, i), label=option[:80], row=i // 2, style=discord.ButtonStyle.primary))

    def text(self, result: str = "") -> str:
        return f"❓ **{self.question}**" + (f"\n{result}" if result else "")

    async def pick(self, interaction: discord.Interaction, i: int) -> None:
        won = self.options[i] == self.right
        self.lock()
        for n, button in enumerate(self.children):
            button.style = discord.ButtonStyle.success if self.options[n] == self.right else discord.ButtonStyle.danger if n == i else discord.ButtonStyle.secondary  # type: ignore[attr-defined]
        final = _t(self.lang, "✅ Correct!", "✅ Helyes!") if won else _t(self.lang, f"❌ The answer: **{self.right}**", f"❌ A helyes válasz: **{self.right}**")
        final += await self.cog.finish(interaction.guild_id, "trivia", self.players, 0 if won else 1, self.lang)
        await interaction.response.edit_message(content=self.text(final), view=self)


# ------------------------------------------------------------------ guess the song or the artist
SONG_TEXT = speaker({
    "song": ("🎵 **Which song is this?**", "🎵 **Melyik szám ez?**", "🎵 **Welches Lied ist das?**", "🎵 **この曲は何？**"),
    "artist": ("🎤 **Who is the artist?**", "🎤 **Ki az előadó?**", "🎤 **Wer ist der Künstler?**", "🎤 **アーティストは誰？**"),
    "how": ("Everybody can guess, the first right answer wins. Time is up {when}.", "Bárki tippelhet, az első jó válasz nyer. Lejár: {when}", "Alle können raten, die erste richtige Antwort gewinnt. Ende: {when}", "誰でも参加できます。最初の正解者の勝ち！終了: {when}"),
    "tip": ("Guess", "Tipp", "Raten", "答える"),
    "hint": ("Hint", "Segítség", "Tipp geben", "ヒント"),
    "wrong": ("❌ That's not it, try again!", "❌ Nem ez az, próbáld újra!", "❌ Leider falsch, versuche es noch einmal!", "❌ 違います。もう一度！"),
    "over": ("Too late, this round is over.", "Elkéstél, ennek a körnek vége.", "Zu spät, diese Runde ist vorbei.", "残念、このラウンドは終了しました。"),
    "won": ("🏆 {who} got it: **{answer}**{coins}", "🏆 {who} eltalálta: **{answer}**{coins}", "🏆 {who} hat es: **{answer}**{coins}", "🏆 {who} さん正解: **{answer}**{coins}"),
    "time": ("⌛ Nobody got it. It was **{answer}**.", "⌛ Senki nem találta el. Ez volt: **{answer}**", "⌛ Niemand hat es erraten. Es war **{answer}**.", "⌛ 正解者なし。答え: **{answer}**"),
    "busy": ("A round is already running in this channel.", "Ebben a csatornában már fut egy kör.", "In diesem Kanal läuft schon eine Runde.", "このチャンネルではすでにラウンドが進行中です。"),
})


class SongForm(Modal):
    def __init__(self, view: "SongRound") -> None:
        super().__init__(title=SONG_TEXT(view.lang, "tip"), timeout=90)
        self.view = view
        self.field: TextInput = TextInput(label=SONG_TEXT(view.lang, view.kind).strip("🎵🎤* ")[:45], max_length=100)
        self.add_item(self.field)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.view.guess(interaction, self.field.value)


class SongRound(View):
    SECONDS = 60

    def __init__(self, cog: "GamesCog", lang: str, kind: str, song: guess.Song) -> None:
        super().__init__(timeout=self.SECONDS)
        self.cog, self.lang, self.kind, self.song = cog, lang, kind, song
        self.answers = [song.title] if kind == "song" else guess.artists(song.artist)
        self.over, self.done = False, asyncio.Event()
        self.message: Any = None
        self.head = SONG_TEXT(lang, kind) + "\n" + SONG_TEXT(lang, "how", when=f"<t:{int(time.time()) + self.SECONDS}:R>")
        self.add_item(pressed(self.ask, label=SONG_TEXT(lang, "tip"), emoji="✍️", style=discord.ButtonStyle.primary))
        self.add_item(pressed(self.help, label=SONG_TEXT(lang, "hint"), emoji="💡", style=discord.ButtonStyle.secondary))

    async def ask(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(SongForm(self))

    async def help(self, interaction: discord.Interaction) -> None:
        with literal():
            await interaction.response.send_message(f"💡 `{guess.hint(self.answers[0])}`", ephemeral=True)

    async def guess(self, interaction: discord.Interaction, text: str) -> None:
        right = not self.over and guess.right(self.answers, text)
        with literal():
            if not right:
                await interaction.response.send_message(SONG_TEXT(self.lang, "over" if self.over else "wrong"), ephemeral=True)
                return
            self.over = True
            await interaction.response.defer()
            coins = await self.cog.finish(interaction.guild_id, self.kind, [interaction.user], 0, self.lang)
            await self.close(SONG_TEXT(self.lang, "won", who=interaction.user.mention, answer=self.name(), coins=coins))

    def name(self) -> str:
        return discord.utils.escape_markdown(f"{self.song.artist} - {self.song.title}")

    async def close(self, text: str) -> None:
        self.over = True
        self.stop()
        self.done.set()
        card = discord.Embed(description=text, color=0x8B7CFF)
        if self.song.cover:
            card.set_thumbnail(url=self.song.cover)
        try:
            with literal():
                await self.message.edit(content=SONG_TEXT(self.lang, self.kind), embed=card, view=None)
        except discord.HTTPException:
            pass

    async def on_timeout(self) -> None:
        if not self.over:
            await self.close(SONG_TEXT(self.lang, "time", answer=self.name()))


# ------------------------------------------------------------------ the cog
class GamesCog(commands.Cog, name="Játékok"):
    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot
        self._songs: set[int] = set()   # channels with a running song round
        self._heard: dict[int, list[str]] = {}
        self._rewarded: dict[tuple[int, int, int], int] = {}   # (day, guild, user) -> paid wins

    async def finish(self, guild_id: int | None, game: str, players: list[Any], winner: int, lang: str) -> str:
        """Store the result and pay the winner. winner: index in players, -1 = draw, 1 with one player = lost."""
        if guild_id is None:
            return ""
        try:
            for i, p in enumerate(players):
                if not p.bot:
                    await self.bot.db.record_game(guild_id, p.id, game, "draw" if winner == -1 else "win" if winner == i else "loss")
            if winner < 0 or winner >= len(players) or players[winner].bot:
                return ""
            cfg = await extras.load(self.bot.db, guild_id)
            day, user = int(time.time() // 86400), players[winner]
            if any(k[0] != day for k in self._rewarded):
                self._rewarded = {k: v for k, v in self._rewarded.items() if k[0] == day}
            key = (day, guild_id, user.id)
            amount = int(cfg["games_reward"] or 0)
            if amount <= 0 or self._rewarded.get(key, 0) >= REWARDED_WINS_PER_DAY:
                return ""
            self._rewarded[key] = self._rewarded.get(key, 0) + 1
            await self.bot.db.add_coins(guild_id, user.id, amount)
            return f"  +{amount} 🪙"
        except Exception:  # noqa: BLE001 - a finished game must always show its result
            logger.exception("Játék eredmény mentése sikertelen (guild=%s)", guild_id)
            return ""

    async def ready(self, interaction: discord.Interaction) -> str | None:
        """Server language when games may be played here, otherwise answers and returns None."""
        lang = await self.bot.db.get_language(interaction.guild_id)
        if interaction.guild_id is None:   # turning games off: DISABLED_MODULES in .env
            await interaction.response.send_message(_t(lang, "Use this on a server.", "Ezt egy szerveren használd."), ephemeral=True)
            return None
        return lang

    async def start(self, interaction: discord.Interaction, view: GameView) -> None:
        await interaction.response.send_message(view.text(), view=view)  # type: ignore[attr-defined]
        view.message = await interaction.original_response()

    async def duel(self, interaction: discord.Interaction, opponent: discord.User | None, factory: type[GameView], name: str) -> None:
        lang = await self.ready(interaction)
        if lang is None:
            return
        if opponent and opponent.id == interaction.user.id:
            await interaction.response.send_message(_t(lang, "You can't play against yourself.", "Magad ellen nem játszhatsz."), ephemeral=True)
            return
        rival = opponent if opponent and not opponent.bot else interaction.guild.me if interaction.guild else self.bot.user
        pair = [interaction.user, rival]
        if rival.bot:
            await self.start(interaction, factory(self, lang, pair))  # type: ignore[call-arg]
            return
        view = Challenge(self, lang, pair, factory)
        en, hu = GAMES[name]
        await interaction.response.send_message(_t(
            lang, f"⚔️ {rival.mention}, {interaction.user.mention} challenges you: **{en}**!",
            f"⚔️ {rival.mention}, {interaction.user.mention} kihívott: **{hu}**!"), view=view,
            allowed_mentions=discord.AllowedMentions(users=[rival]))
        view.message = await interaction.original_response()

    async def solo(self, interaction: discord.Interaction, factory: type[GameView]) -> None:
        lang = await self.ready(interaction)
        if lang is not None:
            await self.start(interaction, factory(self, lang, interaction.user))  # type: ignore[call-arg, arg-type]

    game = app_commands.Group(name="game", description="Mini games: tic-tac-toe, connect four, hangman, trivia and more.", guild_only=True)

    @game.command(name="tictactoe", description="Tic-tac-toe against a member or the bot.")
    @app_commands.describe(opponent="Leave empty to play against the bot")
    async def tictactoe(self, interaction: discord.Interaction, opponent: discord.User | None = None) -> None:
        await self.duel(interaction, opponent, TicTacToe, "tictactoe")

    @game.command(name="connect4", description="Connect four against a member or the bot.")
    @app_commands.describe(opponent="Leave empty to play against the bot")
    async def connect4(self, interaction: discord.Interaction, opponent: discord.User | None = None) -> None:
        await self.duel(interaction, opponent, ConnectFour, "connect4")

    @game.command(name="rps", description="Rock paper scissors against a member or the bot.")
    @app_commands.describe(opponent="Leave empty to play against the bot")
    async def rps(self, interaction: discord.Interaction, opponent: discord.User | None = None) -> None:
        await self.duel(interaction, opponent, RockPaperScissors, "rps")

    @game.command(name="memory", description="Find the eight pairs.")
    async def memory(self, interaction: discord.Interaction) -> None:
        await self.solo(interaction, Memory)

    @game.command(name="hangman", description="Guess the word letter by letter.")
    async def hangman(self, interaction: discord.Interaction) -> None:
        await self.solo(interaction, Hangman)

    @game.command(name="word", description="Guess the five letter word in six tries.")
    async def word(self, interaction: discord.Interaction) -> None:
        await self.solo(interaction, WordGuess)

    @game.command(name="number", description="Guess the number from 1 to 100.")
    async def number(self, interaction: discord.Interaction) -> None:
        await self.solo(interaction, NumberGuess)

    @game.command(name="highlow", description="Will the next card be higher or lower?")
    async def highlow(self, interaction: discord.Interaction) -> None:
        await self.solo(interaction, HighLow)

    @game.command(name="trivia", description="Answer a general knowledge question.")
    async def trivia(self, interaction: discord.Interaction) -> None:
        await self.solo(interaction, Trivia)

    @game.command(name="minesweeper", description="A minesweeper board made of spoilers.")
    @app_commands.describe(difficulty="Number of mines")
    @app_commands.choices(difficulty=[app_commands.Choice(name="Easy / Könnyű (8)", value=8), app_commands.Choice(name="Normal / Közepes (12)", value=12),
                                      app_commands.Choice(name="Hard / Nehéz (18)", value=18)])
    async def minesweeper(self, interaction: discord.Interaction, difficulty: app_commands.Choice[int] | None = None) -> None:
        lang = await self.ready(interaction)
        if lang is None:
            return
        mines = difficulty.value if difficulty else 12
        await interaction.response.send_message(f"💣 **{_t(lang, 'Minesweeper', 'Aknakereső')}** - {mines}\n{mg.minesweeper(8, mines)}")

    @game.command(name="twentyone", description="Card game: get closer to 21 than the bot.")
    @app_commands.describe(coins="With how many coins? Leave it out to play without")
    async def twentyone(self, interaction: discord.Interaction, coins: app_commands.Range[int, 10] | None = None) -> None:
        if await self.ready(interaction) is None:
            return
        arcade: Any = self.bot.get_cog("Minijátékok")
        if arcade is None:
            await interaction.response.send_message("⚠️ Module unavailable.", ephemeral=True)
            return
        await arcade.twentyone(interaction, (coins or 0) if running(self.bot, "arcade") else 0)

    @game.command(name="8ball", description="Ask the magic ball a yes or no question.")
    @app_commands.describe(question="Your question")
    async def eight_ball(self, interaction: discord.Interaction, question: app_commands.Range[str, 1, 300]) -> None:
        lang = await self.ready(interaction)
        if lang is None:
            return
        answer = _rng.choice([("Definitely yes! ✨", "Egyértelműen igen! ✨"), ("All signs point to yes. 🔮", "Minden jel arra mutat, hogy igen. 🔮"),
                              ("Without a doubt.", "Kétségkívül így lesz."), ("I'm not sure, ask again later. 🤔", "Nem vagyok benne biztos, kérdezd újra később. 🤔"),
                              ("Better not tell you now.", "Jobb, ha most nem mondom meg."), ("My answer is no. ❌", "A válaszom: nem. ❌"),
                              ("The outlook isn't great.", "A kilátások sajnos nem túl jók."), ("Very doubtful.", "Nagyon kétlem.")])
        await interaction.response.send_message(f"❓ {discord.utils.escape_markdown(question)}\n🎱 **{_t(lang, *answer)}**",
                                                allowed_mentions=discord.AllowedMentions.none())

    @game.command(name="coinflip", description="Flip a coin.")
    async def coinflip(self, interaction: discord.Interaction) -> None:
        lang = await self.ready(interaction)
        if lang is not None:
            await interaction.response.send_message(f"🪙 **{_t(lang, *_rng.choice([('Heads', 'Fej'), ('Tails', 'Írás')]))}**")

    @game.command(name="dice", description="Roll a dice.")
    @app_commands.describe(sides="Number of sides (6 by default)")
    async def dice(self, interaction: discord.Interaction, sides: app_commands.Range[int, 2, 100] = 6) -> None:
        lang = await self.ready(interaction)
        if lang is not None:
            await interaction.response.send_message(f"🎲 d{sides}: **{_rng.randint(1, sides)}**")

    @game.command(name="rate", description="A playful score for anything you like.")
    @app_commands.describe(thing="What to rate, for example pizza")
    async def rate(self, interaction: discord.Interaction, thing: app_commands.Range[str, 1, 100]) -> None:
        lang = await self.ready(interaction)
        if lang is None:
            return
        score = int(hashlib.md5(thing.lower().strip().encode("utf-8")).hexdigest(), 16) % 11   # the same thing always gets the same score
        await interaction.response.send_message(f"**{discord.utils.escape_markdown(thing)}**: {score}/10\n{'⭐' * score}{'☆' * (10 - score)}",
                                                allowed_mentions=discord.AllowedMentions.none())

    async def _channel_game(self, interaction: discord.Interaction, kind: str) -> None:
        lang = await self.bot.db.get_language(interaction.guild_id)
        cfg = await (self.bot.db.get_counting_settings if kind == "count" else self.bot.db.get_wordchain_settings)(interaction.guild_id)
        if cfg.get("enabled") and cfg.get("channel_id"):
            where = f"<#{cfg['channel_id']}>"
            if kind == "count":
                text = _t(lang, f"🔢 Count together in {where}. The next number is **{int(cfg.get('current') or 0) + 1}**.",
                          f"🔢 Számoljatok együtt itt: {where}. A következő szám: **{int(cfg.get('current') or 0) + 1}**.")
            else:
                last = cfg.get("last_word")
                text = _t(lang, f"🔤 Continue the word chain in {where}." + (f" Last word: **{last}**." if last else ""),
                          f"🔤 Folytassátok a szóláncot itt: {where}." + (f" Utolsó szó: **{last}**." if last else ""))
        else:
            text = _t(lang, "This channel game isn't set up yet. An admin can turn it on with `/channelgame`.",
                      "Ez a csatornajáték még nincs beállítva. Egy admin a `/channelgame` paranccsal kapcsolhatja be.")
        await interaction.response.send_message(text, ephemeral=True)

    async def _song(self, interaction: discord.Interaction, kind: str) -> None:
        lang = await self.ready(interaction)
        if lang is None:
            return
        place = interaction.channel_id
        if place in self._songs:
            await interaction.response.send_message(SONG_TEXT(lang, "busy"), ephemeral=True)
            return
        self._songs.add(place)
        try:
            await interaction.response.defer()
            heard = self._heard.setdefault(interaction.guild_id, [])
            song, sound = await guess.pick(self.bot.session, lang, set(heard))
            self._heard[interaction.guild_id] = [*heard, guess.key(song)][-60:]
            view = SongRound(self, lang, kind, song)
            with literal():
                view.message = await interaction.followup.send(view.head, view=view, file=discord.File(io.BytesIO(sound), "vantiq-guess.m4a" if sound[4:8] == b"ftyp" else "vantiq-guess.mp3"), wait=True)
            try:
                await asyncio.wait_for(view.done.wait(), view.SECONDS + 15)
            except asyncio.TimeoutError:
                pass
        finally:
            self._songs.discard(place)

    @game.command(name="song", description="Listen to a short preview and guess the title. The first right answer wins.")
    async def song(self, interaction: discord.Interaction) -> None:
        await self._song(interaction, "song")

    @game.command(name="artist", description="Listen to a short preview and guess the artist. The first right answer wins.")
    async def artist(self, interaction: discord.Interaction) -> None:
        await self._song(interaction, "artist")

    @game.command(name="counting", description="Where the counting channel is and which number comes next.")
    async def counting(self, interaction: discord.Interaction) -> None:
        await self._channel_game(interaction, "count")

    @game.command(name="wordchain", description="Where the word chain is and what the last word was.")
    async def wordchain(self, interaction: discord.Interaction) -> None:
        await self._channel_game(interaction, "chain")

    @game.command(name="leaderboard", description="The best players of this server.")
    @app_commands.describe(game="Only this game")
    @app_commands.choices(game=[app_commands.Choice(name=f"{en} / {hu}", value=k) for k, (en, hu) in GAMES.items()])
    async def leaderboard(self, interaction: discord.Interaction, game: app_commands.Choice[str] | None = None) -> None:
        lang = await self.bot.db.get_language(interaction.guild_id)
        rows = await self.bot.db.game_leaderboard(interaction.guild_id, game.value if game else None)
        lines = [f"**{i}.** <@{r['user_id']}> - 🏆 {r['wins']} · {r['losses']} · {r['draws']}" for i, r in enumerate(rows, 1)]
        embed = discord.Embed(title=_t(lang, "🎮 Game leaderboard", "🎮 Játék ranglista") + (f" - {game.name}" if game else ""), color=0x5865F2,
                              description="\n".join(lines) or _t(lang, "Nobody has won a game yet.", "Még senki nem nyert játékot."))
        embed.set_footer(text=_t(lang, "wins · losses · draws", "győzelem · vereség · döntetlen"))
        await interaction.response.send_message(embed=embed, allowed_mentions=discord.AllowedMentions.none())


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(GamesCog(bot))
