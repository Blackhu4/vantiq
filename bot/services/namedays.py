"""Name days from bot/resources/namedays.json."""
from __future__ import annotations

import calendar
import functools
import json
import unicodedata
from datetime import date, timedelta
from pathlib import Path

FILE = Path(__file__).resolve().parent.parent / "resources" / "namedays.json"
CALENDARS = {"hu": "Magyar", "de": "Deutsch", "cz": "Čeština", "pl": "Polski", "se": "Svenska", "no": "Norsk", "dk": "Dansk"}
MONTHS = {
    "hu": "január február március április május június július augusztus szeptember október november december".split(),
    "en": "January February March April May June July August September October November December".split(),
    "de": "Januar Februar März April Mai Juni Juli August September Oktober November Dezember".split(),
}


@functools.lru_cache(maxsize=1)
def _data() -> dict[str, dict[str, list[str]]]:
    return json.loads(FILE.read_text("utf-8"))


def _key(day: date, cal: str) -> str | None:
    """In a Hungarian leap year 24 February is the extra day, the names after it move by one."""
    if cal == "hu" and calendar.isleap(day.year) and day.month == 2 and day.day >= 24:
        return None if day.day == 24 else f"2-{day.day - 1}"
    return f"{day.month}-{day.day}"


def names(day: date, cal: str = "hu") -> list[str]:
    table = _data().get(cal) or _data()["hu"]
    return list(table.get(_key(day, cal) or "", []))


def fold(name: str) -> str:
    text = unicodedata.normalize("NFKD", name.casefold().strip())
    return "".join(c for c in text if not unicodedata.combining(c))


def search(name: str, today: date, cal: str = "hu") -> list[date]:
    """The next days of a name within a year. The exact spelling goes first, otherwise accents don't matter."""
    want, exact, loose = name.casefold().strip(), [], []
    for i in range(366):
        day = today + timedelta(i)
        found = names(day, cal)
        if any(n.casefold() == want for n in found):
            exact.append(day)
        elif any(fold(n) == fold(name) for n in found):
            loose.append(day)
    return exact or loose


def show(day: date, lang: str) -> str:
    if lang == "ja":
        return f"{day.month}月{day.day}日"
    month = MONTHS.get(lang, MONTHS["en"])[day.month - 1]
    return f"{month} {day.day}." if lang == "hu" else f"{day.day}. {month}" if lang == "de" else f"{month} {day.day}"
