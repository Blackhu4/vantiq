"""Pure rules and word lists of the /game commands (no Discord here, so everything is unit tested)."""
from __future__ import annotations

import random
from typing import Sequence

_rng = random.SystemRandom()

LINES3 = ((0, 1, 2), (3, 4, 5), (6, 7, 8), (0, 3, 6), (1, 4, 7), (2, 5, 8), (0, 4, 8), (2, 4, 6))


def ttt_winner(board: Sequence[str]) -> str | None:
    """'X' / 'O', 'draw', or None while the game goes on."""
    for a, b, c in LINES3:
        if board[a] and board[a] == board[b] == board[c]:
            return board[a]
    return "draw" if all(board) else None


def ttt_move(board: Sequence[str], me: str, other: str, mistake: float = 0.2) -> int:
    """Bot move: full search, with a small chance of a random move so it can be beaten."""
    free = [i for i, v in enumerate(board) if not v]
    if _rng.random() < mistake:
        return _rng.choice(free)

    def score(cells: list[str], turn: str, depth: int) -> int:
        result = ttt_winner(cells)
        if result:
            return 0 if result == "draw" else (10 - depth if result == me else depth - 10)
        values = []
        for i in [i for i, v in enumerate(cells) if not v]:
            cells[i] = turn
            values.append(score(cells, other if turn == me else me, depth + 1))
            cells[i] = ""
        return max(values) if turn == me else min(values)

    cells, best = list(board), []
    for i in free:
        cells[i] = me
        best.append((score(cells, other, 0), i))
        cells[i] = ""
    top = max(v for v, _ in best)
    return _rng.choice([i for v, i in best if v == top])


C4_ROWS, C4_COLS = 6, 7


def c4_drop(board: list[list[str]], col: int, disc: str) -> int | None:
    """Drop a disc; returns the row it landed in (0 = top) or None when the column is full."""
    for row in range(C4_ROWS - 1, -1, -1):
        if not board[row][col]:
            board[row][col] = disc
            return row
    return None


def c4_winner(board: list[list[str]]) -> str | None:
    for r in range(C4_ROWS):
        for c in range(C4_COLS):
            disc = board[r][c]
            if disc and any(all(0 <= r + dr * i < C4_ROWS and 0 <= c + dc * i < C4_COLS and board[r + dr * i][c + dc * i] == disc
                                for i in range(4)) for dr, dc in ((0, 1), (1, 0), (1, 1), (1, -1))):
                return disc
    return "draw" if all(board[0]) else None


def c4_move(board: list[list[str]], me: str, other: str) -> int:
    """Bot move: win, block, avoid handing over a win, prefer the middle."""
    free = [c for c in range(C4_COLS) if not board[0][c]]

    def wins(col: int, disc: str) -> bool:
        copy = [row[:] for row in board]
        c4_drop(copy, col, disc)
        return c4_winner(copy) == disc

    for disc in (me, other):
        for col in free:
            if wins(col, disc):
                return col
    safe = []
    for col in free:
        copy = [row[:] for row in board]
        c4_drop(copy, col, me)
        if copy[0][col]:
            safe.append(col)
            continue
        c4_drop(copy, col, other)
        if c4_winner(copy) != other:
            safe.append(col)
    pool = safe or free
    return _rng.choices(pool, weights=[4 - abs(3 - c) for c in pool])[0]


RPS = {"rock": "🪨", "paper": "📄", "scissors": "✂️"}
_BEATS = {"rock": "scissors", "paper": "rock", "scissors": "paper"}


def rps_result(a: str, b: str) -> int:
    """1 = a wins, -1 = b wins, 0 = draw"""
    return 0 if a == b else 1 if _BEATS[a] == b else -1


def word_marks(secret: str, guess: str) -> str:
    """🟩 right place, 🟨 elsewhere, ⬛ not in the word; repeated letters are counted correctly."""
    marks, left = ["⬛"] * len(secret), list(secret)
    for i, ch in enumerate(guess):
        if ch == secret[i]:
            marks[i] = "🟩"
            left.remove(ch)
    for i, ch in enumerate(guess):
        if marks[i] == "⬛" and ch in left:
            marks[i] = "🟨"
            left.remove(ch)
    return "".join(marks)


def minesweeper(size: int = 8, mines: int = 10) -> str:
    """A ready to send board with spoiler tags; one safe empty area is already open."""
    spots = set(_rng.sample(range(size * size), mines))
    near = lambda i: [r * size + c for r in range(max(0, i // size - 1), min(size, i // size + 2))  # noqa: E731
                      for c in range(max(0, i % size - 1), min(size, i % size + 2)) if r * size + c != i]
    count = [sum(n in spots for n in near(i)) for i in range(size * size)]
    opened: set[int] = set()
    empty = [i for i in range(size * size) if i not in spots and not count[i]]
    queue = [_rng.choice(empty)] if empty else []
    while queue:
        i = queue.pop()
        if i in opened:
            continue
        opened.add(i)
        if not count[i]:
            queue += [n for n in near(i) if n not in opened and n not in spots]
    icons = ["🟦", "1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣"]
    cell = lambda i: "💥" if i in spots else icons[count[i]]  # noqa: E731
    return "\n".join("".join(cell(i) if i in opened else f"||{cell(i)}||" for i in range(r * size, r * size + size))
                     for r in range(size))


WORDS5 = {
    "en": ("apple beach brain bread brush chair chest clock cloud crown dance dream eagle earth fairy field flame fruit "
           "ghost giant glass globe grape green heart honey horse house juice knife laugh lemon light magic metal money "
           "mouse music night ocean onion paint panda paper party peace phone piano pilot pizza plane plant queen radio "
           "river robot royal salad scale shark sheep shirt skate smile snake solar sound space spoon storm sugar sword "
           "table tiger toast torch tower train truck uncle vault video voice water whale wheel world yacht zebra").split(),
    "hu": ("kutya macska barát busz csiga erdő galamb gitár hajós halom iskola kacsa kakas kapus "
           "karom kávés kenyér kígyó kisfiú labda lakat lámpa leves lovas madár málna medve menta mókus narancs óvoda "
           "pálya papír párna piros rádió sajtó sárga sötét szoba szürke tavasz tégla tenger torta tükör város "
           "virág vonat zebra zokni kabát király kocka köves kréta láb lépés magas méhek mozis olasz pokol robot sarok "
           "szent tanár telek tinta tojás törpe udvar utazó villa zászló").split(),
}
WORDS5 = {k: tuple(dict.fromkeys(w for w in v if len(w) == 5)) for k, v in WORDS5.items()}

HANGMAN = {
    "en": ("adventure airplane backpack birthday butterfly calendar chocolate computer crocodile diamond dinosaur elephant "
           "festival firework football galaxy garden gravity guitar hamburger headphones helicopter hospital island "
           "jellyfish keyboard kangaroo ladybug library lighthouse mountain mushroom notebook octopus orchestra painting "
           "pancake penguin pineapple popcorn pyramid rainbow restaurant sandwich satellite skeleton snowflake spaceship "
           "strawberry submarine sunflower telescope treasure umbrella unicorn vampire volcano waterfall windmill").split(),
    "hu": ("ajándék autóbusz billentyűzet csokoládé cseresznye dinoszaurusz elefánt esernyő fagylalt fejhallgató focilabda "
           "gyémánt hangszóró hegedű helikopter hóember húsvét jegesmedve karácsony katicabogár kenguru könyvtár krokodil "
           "lekvár lepke mikrofon napraforgó narancslé naptár palacsinta paradicsom pingvin repülőgép számítógép szemüveg "
           "szivárvány születésnap távcső tengerpart tűzijáték űrhajó világítótorony vízesés vonatjegy zongora").split(),
}

# question, right answer, three wrong answers - English / Hungarian
TRIVIA: list[tuple[tuple[str, str, tuple[str, str, str]], tuple[str, str, tuple[str, str, str]]]] = [
    (("Which planet is the largest in our solar system?", "Jupiter", ("Saturn", "Neptune", "Earth")),
     ("Melyik a Naprendszer legnagyobb bolygója?", "Jupiter", ("Szaturnusz", "Neptunusz", "Föld"))),
    (("How many strings does a standard guitar have?", "6", ("4", "5", "8")),
     ("Hány húrja van egy hagyományos gitárnak?", "6", ("4", "5", "8"))),
    (("What is the chemical symbol of gold?", "Au", ("Ag", "Go", "Gd")),
     ("Mi az arany vegyjele?", "Au", ("Ag", "Ar", "Al"))),
    (("Which is the longest river in Europe?", "Volga", ("Danube", "Rhine", "Dnieper")),
     ("Melyik Európa leghosszabb folyója?", "Volga", ("Duna", "Rajna", "Dnyeper"))),
    (("How many bones does an adult human have?", "206", ("187", "224", "312")),
     ("Hány csontja van egy felnőtt embernek?", "206", ("187", "224", "312"))),
    (("In which year did people first walk on the Moon?", "1969", ("1959", "1972", "1981")),
     ("Melyik évben lépett ember először a Holdra?", "1969", ("1959", "1972", "1981"))),
    (("What is the capital of Australia?", "Canberra", ("Sydney", "Melbourne", "Perth")),
     ("Mi Ausztrália fővárosa?", "Canberra", ("Sydney", "Melbourne", "Perth"))),
    (("Which gas do plants take in for photosynthesis?", "Carbon dioxide", ("Oxygen", "Nitrogen", "Helium")),
     ("Melyik gázt veszik fel a növények a fotoszintézishez?", "Szén-dioxid", ("Oxigén", "Nitrogén", "Hélium"))),
    (("How many sides does a hexagon have?", "6", ("5", "7", "8")),
     ("Hány oldala van egy hatszögnek?", "6", ("5", "7", "8"))),
    (("Who painted the Mona Lisa?", "Leonardo da Vinci", ("Michelangelo", "Van Gogh", "Picasso")),
     ("Ki festette a Mona Lisát?", "Leonardo da Vinci", ("Michelangelo", "Van Gogh", "Picasso"))),
    (("Which animal is the fastest on land?", "Cheetah", ("Lion", "Horse", "Antelope")),
     ("Melyik a leggyorsabb szárazföldi állat?", "Gepárd", ("Oroszlán", "Ló", "Antilop"))),
    (("How many minutes are there in a day?", "1440", ("1240", "1600", "2400")),
     ("Hány percből áll egy nap?", "1440", ("1240", "1600", "2400"))),
    (("Which ocean is the largest?", "Pacific", ("Atlantic", "Indian", "Arctic")),
     ("Melyik a legnagyobb óceán?", "Csendes-óceán", ("Atlanti-óceán", "Indiai-óceán", "Jeges-tenger"))),
    (("What does HTML describe?", "The structure of a web page", ("A database", "A network", "A picture format")),
     ("Mit ír le a HTML?", "Egy weboldal szerkezetét", ("Egy adatbázist", "Egy hálózatot", "Egy képformátumot"))),
    (("How many players of one team are on a football pitch?", "11", ("9", "10", "12")),
     ("Hány játékosa van a pályán egy focicsapatnak?", "11", ("9", "10", "12"))),
    (("What is the square root of 144?", "12", ("11", "14", "16")),
     ("Mennyi 144 négyzetgyöke?", "12", ("11", "14", "16"))),
    (("Which country is shaped like a boot?", "Italy", ("Greece", "Portugal", "Croatia")),
     ("Melyik ország alakja hasonlít egy csizmára?", "Olaszország", ("Görögország", "Portugália", "Horvátország"))),
    (("At what temperature does water boil at sea level?", "100 °C", ("90 °C", "110 °C", "120 °C")),
     ("Hány fokon forr a víz tengerszinten?", "100 °C", ("90 °C", "110 °C", "120 °C"))),
    (("How many hearts does an octopus have?", "3", ("1", "2", "8")),
     ("Hány szíve van egy polipnak?", "3", ("1", "2", "8"))),
    (("Which language has the most native speakers?", "Mandarin Chinese", ("English", "Spanish", "Hindi")),
     ("Melyik nyelvnek van a legtöbb anyanyelvi beszélője?", "Mandarin kínai", ("Angol", "Spanyol", "Hindi"))),
    (("What do bees make?", "Honey", ("Milk", "Silk", "Salt")),
     ("Mit készítenek a méhek?", "Mézet", ("Tejet", "Selymet", "Sót"))),
    (("How many colours are in a rainbow?", "7", ("5", "6", "9")),
     ("Hány színből áll a szivárvány?", "7", ("5", "6", "9"))),
    (("Which is the smallest prime number?", "2", ("0", "1", "3")),
     ("Melyik a legkisebb prímszám?", "2", ("0", "1", "3"))),
    (("In which city is the Eiffel Tower?", "Paris", ("Rome", "London", "Berlin")),
     ("Melyik városban áll az Eiffel-torony?", "Párizs", ("Róma", "London", "Berlin"))),
]
