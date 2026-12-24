"""Extended multi-language support (en, hu, de, ja) for commands and boost messages."""
SUPPORTED_LANGUAGES = ("en", "hu", "de", "ja")

BOOST_MESSAGES = {
    "en": {
        "title": "## thank you!",
        "body": "{user} just boosted the server {emoji}",
        "footer": "-# that's {count} boosts · level {level} now",
    },
    "hu": {
        "title": "## köszönjük!",
        "body": "{user} éppen boostolta a szervert {emoji}",
        "footer": "-# ez már {count} boost · {level}. szint",
    },
    "de": {
        "title": "## danke schön!",
        "body": "{user} hat den Server gerade geboostet {emoji}",
        "footer": "-# jetzt {count} Boosts · Level {level}",
    },
    "ja": {
        "title": "## ありがとうございます！",
        "body": "{user} がサーバーをブーストしました {emoji}",
        "footer": "-# 合計 {count} ブースト · 現在レベル {level}",
    },
}
