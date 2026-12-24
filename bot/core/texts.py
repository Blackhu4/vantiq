"""Small helper for modules that write their own replies in English, Hungarian, German and Japanese."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

ORDER = {"en": 0, "hu": 1, "de": 2, "ja": 3}


def speaker(table: Mapping[str, tuple[str, str, str, str]]) -> Callable[..., str]:
    def say(lang: str, key: str, **values: Any) -> str:
        text = table[key][ORDER.get(lang, 0)]
        return text.format(**values) if values else text
    return say


_WEB = speaker({
    "missing": ("I couldn't find that.", "Ezt nem találom.", "Das habe ich nicht gefunden.", "見つかりませんでした。"),
    "limit": ("Too many requests right now. Try again in a minute.", "Most túl sok a kérés. Próbáld újra egy perc múlva.", "Gerade zu viele Anfragen. Versuche es in einer Minute noch einmal.", "リクエストが多すぎます。1分後にもう一度お試しください。"),
    "key": ("This service refused the request. The bot owner has to check the API key.", "A szolgáltatás elutasította a kérést. A bot tulajdonosának ellenőriznie kell az API-kulcsot.",
            "Der Dienst hat die Anfrage abgelehnt. Der Besitzer des Bots muss den API-Schlüssel prüfen.", "サービスに拒否されました。ボットの所有者がAPIキーを確認する必要があります。"),
    "down": ("The service isn't answering right now. Try again later.", "A szolgáltatás most nem válaszol. Próbáld újra később.", "Der Dienst antwortet gerade nicht. Versuche es später noch einmal.", "サービスが応答していません。あとでもう一度お試しください。"),
    "address": ("I can't open this address.", "Ezt a címet nem tudom megnyitni.", "Diese Adresse kann ich nicht öffnen.", "このアドレスは開けません。"),
    "big": ("That is too big.", "Ez túl nagy.", "Das ist zu groß.", "サイズが大きすぎます。"),
    "nokey": ("This command isn't set up yet: the bot owner has to add an API key.", "Ez a parancs még nincs beállítva: a bot tulajdonosának meg kell adnia egy API-kulcsot.",
              "Dieser Befehl ist noch nicht eingerichtet: Der Besitzer des Bots muss einen API-Schlüssel eintragen.", "このコマンドはまだ設定されていません。ボットの所有者がAPIキーを追加する必要があります。"),
})


def web_problem(lang: str, kind: str) -> str:
    return "❌ " + _WEB(lang, kind)
