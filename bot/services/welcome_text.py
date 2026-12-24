"""The ready-made welcome and goodbye texts. They follow the language of the server until somebody writes an own one."""
from __future__ import annotations

WELCOME = {
    "en": "Welcome {mention} to {server}! You are member #{membercount}!",
    "hu": "Üdvözlünk {mention} a(z) {server} szerveren! Te vagy a(z) {membercount}. tag!",
    "de": "Willkommen {mention} auf {server}! Du bist Mitglied Nummer {membercount}!",
    "ja": "{mention} さん、{server} へようこそ！あなたは {membercount} 人目のメンバーです！",
}
GOODBYE = {
    "en": "{username} left the server. We now have {membercount} members.",
    "hu": "{username} elhagyta a szervert. Most {membercount} tagunk van.",
    "de": "{username} hat den Server verlassen. Wir sind jetzt {membercount} Mitglieder.",
    "ja": "{username} さんがサーバーを退出しました。現在のメンバーは {membercount} 人です。",
}
# What the first-steps window saved before 1.5.1. Unchanged, they are still ready-made texts.
_EARLIER = {
    "Welcome {mention} to **{server}**! You are member #{membercount}.",
    "Üdv {mention} a **{server}** szerveren! Te vagy a(z) {membercount}. tag.",
    "Willkommen {mention} auf **{server}**! Du bist Mitglied Nummer {membercount}.",
    "**{server}** へようこそ、{mention} さん！あなたは {membercount} 人目のメンバーです。",
}


def localized_template(template: str | None, language: str, *, goodbye: bool = False) -> str:
    """The server's own text as it is; a ready-made text (in any language) in the language of the server."""
    texts = GOODBYE if goodbye else WELCOME
    text = (template or "").strip()
    if not text or text in texts.values() or (not goodbye and text in _EARLIER):
        return texts.get(language, texts["en"])
    return template or ""
