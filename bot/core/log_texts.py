"""Every text of the server log in English, German and Japanese. The log cog is written in Hungarian.

A log shows what members wrote next to the bot's own words, so nothing is guessed here: titles, field names and lines are
looked up as a whole, and a word inside a value is only translated when the cog marked it with ``mark()``.
``tests/test_turn17_features.py`` fires every log event and fails when a Hungarian word is left.
"""
from __future__ import annotations

import re

from bot.core.reply_language import translate

LANGUAGES = ("en", "de", "ja")
_START, _END = "\x02", "\x03"
_MARKED = re.compile(f"{_START}([^{_START}{_END}]*){_END}")
_SLOT = re.compile(r"\{(\d)\}")
_ICON = re.compile(r"^[^\w\[(*]+")

# Hungarian: (English, German, Japanese)
WORDS: dict[str, tuple[str, str, str]] = {
    # titles
    "Tag Csatlakozott": ("Member joined", "Mitglied beigetreten", "メンバーが参加"),
    "Tag Kickelve": ("Member kicked", "Mitglied gekickt", "メンバーをキック"),
    "Tag Elhagyta a Szervert": ("Member left", "Mitglied hat den Server verlassen", "メンバーが退出"),
    "Tag Kitiltva": ("Member banned", "Mitglied gebannt", "メンバーをBAN"),
    "Ban Feloldva": ("Ban removed", "Bann aufgehoben", "BAN解除"),
    "Timeout Kiszabva": ("Timeout given", "Timeout verhängt", "タイムアウト設定"),
    "Timeout Eltávolítva": ("Timeout removed", "Timeout aufgehoben", "タイムアウト解除"),
    "Becenév Megváltoztatva": ("Nickname changed", "Spitzname geändert", "ニックネーム変更"),
    "Szerepkör Módosítás": ("Roles changed", "Rollen geändert", "ロール変更"),
    "Hang Moderáció": ("Voice moderation", "Sprachmoderation", "ボイスモデレーション"),
    "Voice Csatorna Csatlakozás": ("Joined a voice channel", "Sprachkanal betreten", "ボイスチャンネルに参加"),
    "Voice Csatorna Elhagyva": ("Left a voice channel", "Sprachkanal verlassen", "ボイスチャンネルから退出"),
    "Voice Csatorna Váltás": ("Switched voice channels", "Sprachkanal gewechselt", "ボイスチャンネルを移動"),
    "Szerepkör Létrehozva": ("Role created", "Rolle erstellt", "ロール作成"),
    "Szerepkör Törölve": ("Role deleted", "Rolle gelöscht", "ロール削除"),
    "Szerepkör Módosítva": ("Role changed", "Rolle geändert", "ロール変更"),
    "Csatorna Létrehozva": ("Channel created", "Kanal erstellt", "チャンネル作成"),
    "Csatorna Törölve": ("Channel deleted", "Kanal gelöscht", "チャンネル削除"),
    "Csatorna Módosítva": ("Channel changed", "Kanal geändert", "チャンネル変更"),
    "Szál Létrehozva": ("Thread created", "Thread erstellt", "スレッド作成"),
    "Szál Törölve": ("Thread deleted", "Thread gelöscht", "スレッド削除"),
    "Szerver Beállítás Módosítva": ("Server settings changed", "Servereinstellungen geändert", "サーバー設定変更"),
    "Emojik Módosítva": ("Emojis changed", "Emojis geändert", "絵文字変更"),
    "Matricák Módosítva": ("Stickers changed", "Sticker geändert", "スタンプ変更"),
    "Meghívó Létrehozva": ("Invite created", "Einladung erstellt", "招待作成"),
    "Meghívó Törölve": ("Invite deleted", "Einladung gelöscht", "招待削除"),
    "Log Teszt": ("Log test", "Log-Test", "ログテスト"),
    "Log Rendszer Aktiválva": ("Logging is on", "Protokoll ist an", "ログを有効化"),
    "Rang felvéve (role panel)": ("Role added (role panel)", "Rolle erhalten (Rollenpanel)", "ロール取得（ロールパネル）"),
    "Rang levéve (role panel)": ("Role removed (role panel)", "Rolle abgelegt (Rollenpanel)", "ロール解除（ロールパネル）"),
    "Role panel létrehozva": ("Role panel created", "Rollenpanel erstellt", "ロールパネル作成"),
    "Role panel közzétéve": ("Role panel published", "Rollenpanel veröffentlicht", "ロールパネル公開"),
    "Role panel törölve": ("Role panel deleted", "Rollenpanel gelöscht", "ロールパネル削除"),
    # field names
    "Felhasználó": ("User", "Nutzer", "ユーザー"),
    "Moderátor": ("Moderator", "Moderator", "モデレーター"),
    "Indoklás": ("Reason", "Grund", "理由"),
    "Fiók létrehozva": ("Account created", "Konto erstellt", "アカウント作成"),
    "Tagok száma": ("Member count", "Mitgliederzahl", "メンバー数"),
    "Csatlakozott": ("Joined", "Beigetreten", "参加日"),
    "Szerepkörök": ("Roles", "Rollen", "ロール"),
    "Lejár": ("Expires", "Läuft ab", "期限"),
    "Eltávolította": ("Removed by", "Entfernt von", "解除した人"),
    "Módosította": ("Changed by", "Geändert von", "変更した人"),
    "Létrehozta": ("Created by", "Erstellt von", "作成した人"),
    "Törölte": ("Deleted by", "Gelöscht von", "削除した人"),
    "Régi": ("Before", "Vorher", "変更前"),
    "Új": ("After", "Nachher", "変更後"),
    "Hozzáadva": ("Added", "Hinzugefügt", "追加"),
    "Eltávolítva": ("Removed", "Entfernt", "削除"),
    "Törölve": ("Removed", "Entfernt", "削除"),
    "Átnevezve": ("Renamed", "Umbenannt", "名前変更"),
    "Szerver némítás": ("Server mute", "Server-Stummschaltung", "サーバーミュート"),
    "Szerver süketítés": ("Server deafen", "Server-Taubschaltung", "サーバースピーカーミュート"),
    "Csatorna": ("Channel", "Kanal", "チャンネル"),
    "Csatorna neve": ("Channel name", "Kanalname", "チャンネル名"),
    "Innen": ("From", "Von", "移動元"),
    "Ide": ("To", "Nach", "移動先"),
    "Szerepkör": ("Role", "Rolle", "ロール"),
    "Szerepkör neve": ("Role name", "Rollenname", "ロール名"),
    "Szín": ("Color", "Farbe", "色"),
    "Hozható": ("Shown separately", "Separat angezeigt", "別に表示"),
    "Külön megjelenítés": ("Shown separately", "Separat angezeigt", "別に表示"),
    "Mentionálható": ("Mentionable", "Erwähnbar", "メンション可能"),
    "Név": ("Name", "Name", "名前"),
    "Jogok": ("Permissions", "Rechte", "権限"),
    "Jogosultságok": ("Permissions", "Rechte", "権限"),
    "Típus": ("Type", "Typ", "種類"),
    "Kategória": ("Category", "Kategorie", "カテゴリ"),
    "Téma": ("Topic", "Thema", "トピック"),
    "Felhasználói limit": ("User limit", "Nutzerlimit", "人数制限"),
    "Slowmode": ("Slowmode", "Slowmode", "低速モード"),
    "Szál": ("Thread", "Thread", "スレッド"),
    "Szál neve": ("Thread name", "Thread-Name", "スレッド名"),
    "Szülő csatorna": ("Parent channel", "Übergeordneter Kanal", "親チャンネル"),
    "Szerver neve": ("Server name", "Servername", "サーバー名"),
    "Szerver ikon": ("Server icon", "Serversymbol", "サーバーアイコン"),
    "Leírás": ("Description", "Beschreibung", "説明"),
    "Ellenőrzési szint": ("Verification level", "Verifizierungsstufe", "認証レベル"),
    "Tartalom szűrő": ("Content filter", "Inhaltsfilter", "コンテンツフィルター"),
    "Egyedi meghívó": ("Custom invite", "Eigene Einladung", "カスタム招待"),
    "Kód": ("Code", "Code", "コード"),
    "Max. használat": ("Max. uses", "Max. Nutzungen", "最大使用回数"),
    "Gombok": ("Buttons", "Buttons", "ボタン"),
    # words inside values
    "Ismeretlen": ("Unknown", "Unbekannt", "不明"),
    "Nincs indoklás megadva.": ("No reason given.", "Kein Grund angegeben.", "理由は記入されていません。"),
    "Nincs": ("None", "Keine", "なし"),
    "nincs": ("none", "keiner", "なし"),
    "Igen": ("Yes", "Ja", "はい"),
    "Nem": ("No", "Nein", "いいえ"),
    "Be": ("On", "An", "オン"),
    "Ki": ("Off", "Aus", "オフ"),
    "Soha": ("Never", "Nie", "なし"),
    "Korlátlan": ("Unlimited", "Unbegrenzt", "無制限"),
    "Megváltozott": ("Changed", "Geändert", "変更あり"),
    "Előtte": ("Before", "Vorher", "変更前"),
    "Utána": ("After", "Nachher", "変更後"),
    "fő": ("main", "Hauptkanal", "メイン"),
    "Tagok": ("Members", "Mitglieder", "メンバー"),
    "Moderáció": ("Moderation", "Moderation", "モデレーション"),
    "AutoMod & Anti-Raid": ("AutoMod & anti-raid", "AutoMod & Anti-Raid", "AutoMod・荒らし対策"),
    "Tag változások": ("Member changes", "Mitgliederänderungen", "メンバーの変更"),
    "Üzenetek": ("Messages", "Nachrichten", "メッセージ"),
    "Hang": ("Voice", "Sprache", "ボイス"),
    "Rangok": ("Roles", "Rollen", "ロール"),
    "Csatornák": ("Channels", "Kanäle", "チャンネル"),
    "Szerver": ("Server", "Server", "サーバー"),
    # AutoMod and Anti-Raid
    "Művelet": ("Action", "Aktion", "処置"),
    "Tartalom": ("Content", "Inhalt", "内容"),
    "Ok": ("Reason", "Grund", "理由"),
    "Üzenet törölve": ("Message deleted", "Nachricht gelöscht", "メッセージ削除"),
    "Figyelmeztetés": ("Warning", "Verwarnung", "警告"),
    # role panels
    "Tag": ("Member", "Mitglied", "メンバー"),
    "Rang": ("Role", "Rolle", "ロール"),
    "Role panel módosítva": ("Role panel changed", "Rollenpanel geändert", "ロールパネル変更"),
    "Levéve (exclusive)": ("Taken away (exclusive)", "Entfernt (exklusiv)", "解除（排他）"),
    "Végrehajtotta": ("Done by", "Ausgeführt von", "実行した人"),
    # what the bot is missing in the log channel
    "Hiányzó botjogosultság": ("The bot is missing these permissions", "Dem Bot fehlen diese Rechte", "Botに不足している権限"),
    "Csatorna megtekintése": ("View Channel", "Kanal anzeigen", "チャンネルを見る"),
    "Üzenetek küldése": ("Send Messages", "Nachrichten senden", "メッセージを送信"),
    "Linkek beágyazása": ("Embed Links", "Links einbetten", "埋め込みリンク"),
    "Üzenetküldés szálakban": ("Send Messages in Threads", "Nachrichten in Threads senden", "スレッドでメッセージを送信"),
}

# Whole lines with slots. Member names and mentions go through unchanged.
LINES: dict[str, tuple[str, str, str]] = {
    "{0} csatlakozott.": ("{0} joined.", "{0} ist beigetreten.", "{0} が参加しました。"),
    "⚠️ **Fiatal fiók!** ({0} napos)": ("⚠️ **New account!** ({0} days old)", "⚠️ **Neues Konto!** ({0} Tage alt)", "⚠️ **新しいアカウント！**（作成から {0} 日）"),
    "{0} ki lett rúgva.": ("{0} was kicked.", "{0} wurde gekickt.", "{0} がキックされました。"),
    "{0} elhagyta a szervert.": ("{0} left the server.", "{0} hat den Server verlassen.", "{0} がサーバーを退出しました。"),
    "{0} ki lett tiltva.": ("{0} was banned.", "{0} wurde gebannt.", "{0} がBANされました。"),
    "{0} kitiltása feloldva.": ("{0} was unbanned.", "Der Bann von {0} wurde aufgehoben.", "{0} のBANが解除されました。"),
    "{0} timeout-ot kapott.": ("{0} was timed out.", "{0} hat einen Timeout bekommen.", "{0} がタイムアウトになりました。"),
    "{0} timeout-ja eltávolítva.": ("The timeout of {0} was removed.", "Der Timeout von {0} wurde aufgehoben.", "{0} のタイムアウトが解除されました。"),
    "{0} beceneve módosult.": ("The nickname of {0} changed.", "Der Spitzname von {0} wurde geändert.", "{0} のニックネームが変わりました。"),
    "{0} szerepkörei megváltoztak.": ("The roles of {0} changed.", "Die Rollen von {0} wurden geändert.", "{0} のロールが変わりました。"),
    "{0} felvette a(z) {1} rangot a {2} panelen.": ("{0} took the role {1} on panel {2}.", "{0} hat die Rolle {1} im Panel {2} genommen.", "{0} がパネル {2} でロール {1} を取得しました。"),
    "{0} levette a(z) {1} rangot a {2} panelen.": ("{0} dropped the role {1} on panel {2}.", "{0} hat die Rolle {1} im Panel {2} abgelegt.", "{0} がパネル {2} でロール {1} を外しました。"),
    "{0} elhagyta.": ("{0} left.", "{0} hat den Kanal verlassen.", "{0} が退出しました。"),
    "{0} csatornát váltott.": ("{0} switched channels.", "{0} hat den Kanal gewechselt.", "{0} がチャンネルを移動しました。"),
    "Log rendszer beállítva.": ("Logging is set up.", "Das Protokoll ist eingerichtet.", "ログを設定しました。"),
    "Beállította: {0}": ("Set up by: {0}", "Eingerichtet von: {0}", "設定した人：{0}"),
    "Ez a csatorna működik. Ide kerül: {0}": ("This channel works. It receives: {0}", "Dieser Kanal funktioniert. Hier landet: {0}", "このチャンネルは正常です。送信内容：{0}"),
    "Kérte: {0}": ("Requested by: {0}", "Angefordert von: {0}", "実行した人：{0}"),
    "Csatorna ID: {0}": ("Channel ID: {0}", "Kanal-ID: {0}", "チャンネルID: {0}"),
    "Szál ID: {0}": ("Thread ID: {0}", "Thread-ID: {0}", "スレッドID: {0}"),
    "Szerver ID: {0}": ("Server ID: {0}", "Server-ID: {0}", "サーバーID: {0}"),
    "Kód: {0}": ("Code: {0}", "Code: {0}", "コード: {0}"),
}
_COMPILED = [(re.compile("(.+)".join(re.escape(p) for p in re.split(r"\{\d\}", hu))), to) for hu, to in LINES.items()]


def mark(word: str) -> str:
    """A word of the bot inside a value that otherwise holds names: ``f"{role.name} ({mark('nincs')})"``."""
    return f"{_START}{word}{_END}"


def _word(word: str, at: int) -> str:
    return WORDS[word][at] if word in WORDS else translate(word, LANGUAGES[at], True)


def value(text: str, lang: str) -> str:
    """The value of a field: only the marked words change. Also removes the marks for Hungarian servers."""
    at = LANGUAGES.index(lang) if lang in LANGUAGES else -1
    text = _MARKED.sub(lambda m: _word(m[1], at) if at >= 0 else m[1], text)
    return text.replace(_START, "").replace(_END, "")


def label(text: str, lang: str) -> str:
    """A title or the name of a field, with or without an emoji in front."""
    text = value(text, lang)
    if lang not in LANGUAGES or text in WORDS:
        return _word(text, LANGUAGES.index(lang)) if lang in LANGUAGES else text
    icon = _ICON.match(text)
    head = icon[0] if icon else ""
    return head + _word(text[len(head):], LANGUAGES.index(lang))


def lines(text: str, lang: str) -> str:
    """A description or a footer."""
    text = value(text, lang)
    if lang not in LANGUAGES:
        return text
    at, out = LANGUAGES.index(lang), []
    for line in text.split("\n"):
        for pattern, to in _COMPILED:
            found = pattern.fullmatch(line)
            if found:
                line = _SLOT.sub(lambda m, f=found: f[int(m[1]) + 1], to[at])
                break
        out.append(line)
    return "\n".join(out)


def problem(text: str, lang: str) -> str:
    """Why the bot can't write into a log channel."""
    if lang not in LANGUAGES:
        return text
    at = LANGUAGES.index(lang)
    head, colon, names = text.partition(": ")
    return f"{_word(head, at)}: {', '.join(_word(n, at) for n in names.split(', '))}" if colon else _word(text, at)


def automod_log(lang: str, rows: list[tuple[str, str]]) -> str:
    """The lines of an AutoMod or Anti-Raid report. Everything but the content of the message may be a phrase of the bot."""
    return "\n".join(f"**{label(name, lang)}:** {text if name == 'Tartalom' or lang not in LANGUAGES else _word(text, LANGUAGES.index(lang))}" for name, text in rows)
