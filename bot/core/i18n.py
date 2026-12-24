"""
Tiny per-guild translation layer. Each guild picks a language (/language);
cogs call ``await tr(bot, guild_id, key, **fmt)``. Unsupported languages fall back to English.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from discord import Locale, app_commands
from bot.core.command_catalog import DESCRIPTIONS as CATALOG_DESCRIPTIONS
try:
    # Preserve expanded translations from older versions, if installed.
    from bot.core.command_descriptions import DESCRIPTIONS as EXTENDED_DESCRIPTIONS
except ImportError:
    EXTENDED_DESCRIPTIONS = {}

if TYPE_CHECKING:
    from bot.core.bot import CommunityBot

LANGUAGES = {"en": "🇬🇧 English", "hu": "🇭🇺 Magyar", "de": "🇩🇪 Deutsch", "ja": "🇯🇵 日本語"}

# For options that have no description of their own ("…" in discord.py).
EMPTY_DESCRIPTIONS: dict[str, dict[str, str]] = {
    "amount": {"en": "How much?", "hu": "Mennyit?", "de": "Wie viel?", "ja": "数量", "es": "¿Cuánto?", "fr": "Combien ?"},
    "level": {"en": "Which level?", "hu": "Hányas szint?", "de": "Welches Level?", "ja": "レベル", "es": "¿Qué nivel?", "fr": "Quel niveau ?"},
    "rarity": {"en": "Which animals?", "hu": "Melyik állatok?", "de": "Welche Tiere?", "ja": "どの動物？", "es": "¿Qué animales?", "fr": "Quels animaux ?"},
    "action": {"en": "What should happen?", "hu": "Mi történjen?", "de": "Was soll passieren?", "ja": "何をしますか？", "es": "¿Qué debe pasar?", "fr": "Que faut-il faire ?"},
    "target": {"en": "Who should it be for?", "hu": "Kire vonatkozzon?", "de": "Für wen soll es gelten?", "ja": "対象", "es": "¿Para quién?", "fr": "Pour qui ?"},
}

# Generic option descriptions used by many commands. Discord renders slash metadata
# in the viewer's client language, independently of the guild's reply language.
PARAMETER_DESCRIPTIONS: dict[str, dict[str, str]] = {
    "channel": {"en": "Choose the target text channel.", "hu": "Válaszd ki a cél szöveges csatornát.", "de": "Wähle den Ziel-Textkanal aus.", "ja": "送信先のテキストチャンネルを選択します。"},
    "style": {"en": "Choose how the notification is displayed.", "hu": "Válaszd ki az értesítés megjelenését.", "de": "Wähle die Darstellung der Benachrichtigung.", "ja": "通知の表示形式を選択します。"},
    "message": {"en": "Message text or template.", "hu": "Üzenetszöveg vagy sablon.", "de": "Nachrichtentext oder Vorlage.", "ja": "メッセージ本文またはテンプレート。"},
    "emoji": {"en": "Unicode emoji or a custom server emoji.", "hu": "Unicode vagy egyéni szerver emoji.", "de": "Unicode- oder benutzerdefiniertes Server-Emoji.", "ja": "Unicode絵文字またはサーバー独自の絵文字。"},
    "language": {"en": "Choose the bot's reply language for this server.", "hu": "Válaszd ki a bot válaszainak nyelvét ezen a szerveren.", "de": "Wähle die Antwortsprache des Bots für diesen Server.", "ja": "このサーバーで使用するボットの返信言語を選択します。"},
    "member": {"en": "Choose a server member.", "hu": "Válassz egy szervertagot.", "de": "Wähle ein Servermitglied aus.", "ja": "サーバーメンバーを選択します。"},
    "user": {"en": "Choose a user.", "hu": "Válassz egy felhasználót.", "de": "Wähle einen Benutzer aus.", "ja": "ユーザーを選択します。"},
    "role": {"en": "Choose a server role.", "hu": "Válassz egy szerverrangot.", "de": "Wähle eine Serverrolle aus.", "ja": "サーバーロールを選択します。"},
    "reason": {"en": "Optional reason for this action.", "hu": "A művelet opcionális indoka.", "de": "Optionale Begründung für diese Aktion.", "ja": "この操作の任意の理由。"},
    "title": {"en": "Message title.", "hu": "Az üzenet címe.", "de": "Titel der Nachricht.", "ja": "メッセージのタイトル。"},
}

STRINGS: dict[str, dict[str, str]] = {
    # generic
    "setup_title": {"en": "⚙️ Server Setup Center", "hu": "⚙️ Szerver Konfigurációs Központ"},
    "setup_intro": {"en": "Welcome to the server setup wizard!\n\nChoose a module below to configure channels, roles and features.",
                    "hu": "Üdvözlünk a szerver beállítási varázslójában!\n\nVálassz egy modult a csatornák, rangok és funkciók beállításához."},
    "no_money": {"hu": "❌ Nincs elég pénzed! Pénztárca: **{wallet:,}** 🪙",
                 "en": "❌ You don't have enough money! Wallet: **{wallet:,}** 🪙"},
    "cooldown": {"hu": "⏳ Várj még **{s}** másodpercet!", "en": "⏳ Wait **{s}** more seconds!"},
    "lang_set": {"hu": "✅ A szerver nyelve mostantól: **{language_name}**", "en": "✅ Server language is now: **{language_name}**"},
    # hunt
    "hunt_title": {"hu": "🌿 Az erdőben", "en": "🌿 In the forest"},
    "hunt_caught": {"hu": "**{user}** ezekkel találkozott:", "en": "**{user}** met:"},
    "zoo_title": {"hu": "🦁 {name} állatkertje", "en": "🦁 {name}'s zoo"},
    "zoo_empty": {"hu": "Még üres. Próbáld: `/eco explore`", "en": "Still empty. Try `/eco explore`"},
    "zoo_points": {"hu": "Állatkert pontszám: **{points:,}**", "en": "Zoo points: **{points:,}**"},
    "sell_done": {"hu": "💰 Eladtál **{count:,}** állatot **{amount:,}** 🪙-ért.",
                  "en": "💰 Sold **{count:,}** animals for **{amount:,}** 🪙."},
    "sell_none": {"hu": "Nincs mit eladni ebből a ritkaságból.", "en": "Nothing to sell of that rarity."},
    # Media replies (guild language, including private error replies).
    "img_no_media": {"en": "❌ Please provide an image (PNG, JPEG, WebP, or GIF).", "hu": "❌ Adj meg egy képet (PNG, JPEG, WebP vagy GIF)."},
    "img_no_text": {"en": "❌ Please provide some caption text.", "hu": "❌ Adj meg caption szöveget."},
    "img_unrenderable_text": {"en": "❌ The selected font cannot display any of the caption characters. Try some text instead of only emoji.", "hu": "❌ A választott betűtípus a felirat egyik karakterét sem tudja megjeleníteni. Próbálj szöveget is megadni emoji helyett."},
    "img_too_large": {"en": "⚠️ The image is too large (max {mb} MB, {side}×{side} px).", "hu": "⚠️ A kép túl nagy (max {mb} MB, {side}×{side} px)."},
    "img_too_many_frames": {"en": "⚠️ The animation has too many frames (max {max}).", "hu": "⚠️ Az animáció túl sok képkockából áll (max {max})."},
    "img_output_large": {"en": "⚠️ The result is too large to upload. Try a smaller image.", "hu": "⚠️ Az eredmény túl nagy a feltöltéshez. Próbáld kisebb képpel."},
    "img_invalid": {"en": "❌ The file is corrupted or not a valid image.", "hu": "❌ A fájl sérült, vagy nem érvényes kép."},
    "img_unsupported": {"en": "❌ Unsupported file type. (PNG, JPEG, WebP, or GIF required)", "hu": "❌ Ez a fájltípus nem támogatott. (PNG, JPEG, WebP vagy GIF kell)"},
    "img_download_err": {"en": "❌ Could not download the image.", "hu": "❌ A képet nem sikerült letölteni."},
    "img_invalid_url": {"en": "❌ Please use a valid, public https:// image link.", "hu": "❌ Érvényes, nyilvános https:// kép linket adj meg."},
    "img_timeout": {"en": "⚠️ Image processing took too long.", "hu": "⚠️ A képfeldolgozás túl sokáig tartott."},
    "img_busy": {"en": "⏳ Too many image jobs running. Please try again in a moment.", "hu": "⏳ Most túl sok képfeldolgozás fut, próbáld újra pár másodperc múlva."},
    "img_running": {"en": "⏳ You already have an image job running. Please wait for it to finish.", "hu": "⏳ Már fut egy képfeldolgozásod, várd meg, amíg elkészül."},
    "img_no_attach": {"en": "❌ I need **Attach Files** permission in this channel to send the result.", "hu": "❌ A botnak nincs **Attach Files** joga ebben a csatornában, így nem tudja elküldeni a képet."},
    "img_generic_err": {"en": "❌ Image processing failed due to an unexpected error.", "hu": "❌ A képfeldolgozás váratlan hiba miatt nem sikerült."},
    "img_only_animated": {"en": "⚠️ This command requires an animated GIF or WebP.", "hu": "⚠️ Ehhez a parancshoz animált GIF vagy WebP szükséges."},
    "img_invalid_option": {"en": "❌ Invalid effect settings. Please use the allowed option range.", "hu": "❌ Érvénytelen effektbeállítás. Használd a megengedett értéktartományt."},
    "img_user": {"en": "user", "hu": "felhasználó"},
    "img_role": {"en": "role", "hu": "rang"},
    "img_channel": {"en": "channel", "hu": "csatorna"},
    # Slash descriptions: English defaults, Hungarian client-localized metadata.
    "media_desc": {"en": "Edit images and GIFs.", "hu": "Képek és GIF-ek szerkesztése."},
    "media_caption_desc": {"en": "Add a classic meme caption to an image or GIF.", "hu": "Klasszikus meme felirat egy képre vagy GIF-re."},
    "media_gif_desc": {"en": "Convert an image to GIF (still images remain still).", "hu": "Kép átalakítása GIF-fé (az állókép nem fog mozogni)."},
    "media_blur_desc": {"en": "Blur an image or GIF.", "hu": "Kép vagy GIF elmosása."},
    "media_flip_desc": {"en": "Mirror an image horizontally.", "hu": "Kép vízszintes tükrözése."},
    "media_flop_desc": {"en": "Mirror an image vertically.", "hu": "Kép függőleges tükrözése."},
    "media_rotate_desc": {"en": "Rotate an image clockwise.", "hu": "Kép forgatása az óramutató járásával megegyezően."},
    "media_grayscale_desc": {"en": "Convert an image to grayscale.", "hu": "Kép átalakítása szürkeárnyalatossá."},
    "media_invert_desc": {"en": "Invert the colors of an image.", "hu": "Kép színeinek invertálása."},
    "media_pixelate_desc": {"en": "Pixelate an image or GIF.", "hu": "Kép vagy GIF pixelesítése."},
    "media_reverse_desc": {"en": "Reverse an animation's frames.", "hu": "Animáció képkockáinak megfordítása."},
    "media_speed_desc": {"en": "Change animation speed.", "hu": "Animáció sebességének módosítása."},
    "media_slow_desc": {"en": "Slow down an animation.", "hu": "Animáció lassítása."},
    "media_spin_desc": {"en": "Make an image spin in a looping GIF.", "hu": "Forgó, ismétlődő GIF készítése egy képből."},
    "media_stretch_desc": {"en": "Stretch an image horizontally or vertically.", "hu": "Kép nyújtása vízszintesen vagy függőlegesen."},
    "media_sepia_desc": {"en": "Apply a sepia tone to an image.", "hu": "Szépia színhatás alkalmazása egy képre."},
    "media_sharpen_desc": {"en": "Sharpen an image or GIF.", "hu": "Kép vagy GIF élesítése."},
    "media_circle_desc": {"en": "Crop an image into a transparent circle.", "hu": "Kép kör alakú kivágása átlátszó háttérrel."},
    "media_crop_desc": {"en": "Crop an image to a centered square.", "hu": "Kép középre igazított, négyzet alakú kivágása."},
    "media_jpeg_desc": {"en": "Add JPEG compression artifacts to an image.", "hu": "JPEG tömörítési hibák hozzáadása egy képhez."},
    "media_freeze_desc": {"en": "Make an animation play once and stop at its end frame.", "hu": "Animáció egyszeri lejátszása, megállítás a záró képkockánál."},
    "media_unfreeze_desc": {"en": "Make an image sequence loop forever.", "hu": "Képsorozat végtelenített lejátszása."},
    "media_bounce_desc": {"en": "Make an image bounce in a looping GIF.", "hu": "Pattogó, ismétlődő GIF készítése egy képből."},
    "media_squish_desc": {"en": "Animate a squishing image.", "hu": "Összenyomódó kép animálása."},
    "media_slide_desc": {"en": "Make an image slide in a looping GIF.", "hu": "Csúszó, ismétlődő GIF készítése egy képből."},
    "media_hue_desc": {"en": "Shift an image's hue.", "hu": "Kép színárnyalatának eltolása."},
    "media_image_option": {"en": "Image or GIF attachment (PNG, JPEG, WebP, GIF)", "hu": "Kép vagy GIF csatolmány (PNG, JPEG, WebP, GIF)"},
    "media_text_option": {"en": "Caption text", "hu": "A felirat szövege"},
    "media_font_option": {"en": "Font (default: futura)", "hu": "Betűtípus (alapértelmezés: futura)"},
    "media_link_option": {"en": "Public HTTPS image link, if no attachment is provided", "hu": "Nyilvános HTTPS képlink, ha nem csatolsz fájlt"},
    "media_togif_option": {"en": "Force GIF output, even for a still image", "hu": "GIF kimenet kényszerítése állókép esetén is"},
    "media_radius_option": {"en": "Blur radius (1-20; default: 5)", "hu": "Elmosás sugara (1-20; alapérték: 5)"},
    "media_degrees_option": {"en": "Clockwise rotation in degrees (default: 90)", "hu": "Forgatás fokokban (alapérték: 90)"},
    "media_size_option": {"en": "Pixel block size (2-64; default: 16)", "hu": "Pixelblokk mérete (2-64; alapérték: 16)"},
    "media_multiplier_option": {"en": "Speed multiplier (0.25-4; default: 2)", "hu": "Sebességszorzó (0,25-4; alapérték: 2)"},
    "media_factor_option": {"en": "Stretch factor (1-3; default: 2)", "hu": "Nyújtás mértéke (1-3; alapérték: 2)"},
    "media_vertical_option": {"en": "Stretch vertically instead of horizontally", "hu": "Függőleges nyújtás vízszintes helyett"},
    "media_quality_option": {"en": "JPEG quality (1-95; default: 10)", "hu": "JPEG minőség (1-95; alapérték: 10)"},
    "media_frame_option": {"en": "Stop after this frame, starting at 1 (default: last frame)", "hu": "Megállítás e képkocka után, 1-től számolva (alapérték: az utolsó)"},
    "media_hue_option": {"en": "Hue shift in degrees (0-360; default: 90)", "hu": "Színárnyalat-eltolás fokokban (0-360; alapérték: 90)"},
}


def _more_languages() -> None:
    """German and Japanese texts live in a data file; anything missing there falls back to English."""
    try:
        extra = json.loads((Path(__file__).resolve().parent.parent / "resources" / "strings_de_ja.json").read_text("utf-8"))
    except (OSError, ValueError):
        return
    for key, values in extra.items():
        if key in STRINGS:
            STRINGS[key] = {**values, **STRINGS[key]}


_more_languages()


def t(lang: str, key: str, **fmt: Any) -> str:
    entry = STRINGS[key]
    return (entry.get(lang) or entry["en"]).format(**fmt)


async def tr(bot: CommunityBot, guild_id: int | None, key: str, **fmt: Any) -> str:
    return t(await bot.db.get_language(guild_id), key, **fmt)


def command_description(key: str) -> app_commands.locale_str:
    """Mark slash metadata for translation, without translating user-supplied text."""
    return app_commands.locale_str(STRINGS[key]["en"], i18n_key=key)


# Texts of parameters and choices, found by their English wording: hu, de, ja, es, fr.
META_TEXTS: dict[str, tuple[str, str, str, str, str]] = {
    "A number like 500 or 10k, or all": ("Egy szám, például 500 vagy 10k, vagy all", "Eine Zahl wie 500 oder 10k, oder all", "500 や 10k などの数字、または all", "Un número como 500 o 10k, o all", "Un nombre comme 500 ou 10k, ou all"),
    "Channel for alerts": ("Csatorna a riasztásoknak", "Kanal für Meldungen", "通知用チャンネル", "Canal para las alertas", "Salon pour les alertes"),
    "For example 12h, 7d or 4w": ("Például 12h, 7d vagy 4w", "Zum Beispiel 12h, 7d oder 4w", "例：12h、7d、4w", "Por ejemplo 12h, 7d o 4w", "Par exemple 12h, 7d ou 4w"),
    "How many of the 16 fields hide a mine? More mines, bigger prizes": ("Hány mező rejtsen aknát a 16-ból? Több akna, nagyobb nyeremény", "Wie viele der 16 Felder sind Minen? Mehr Minen, mehr Gewinn", "16マス中の地雷の数（多いほど賞金アップ）", "¿Cuántas de las 16 casillas tienen mina? Más minas, más premio", "Combien de cases sur 16 sont minées ? Plus de mines, plus de gain"),
    "IDs or mentions, separated by spaces": ("ID-k vagy említések, szóközzel elválasztva", "IDs oder Erwähnungen, durch Leerzeichen getrennt", "IDまたはメンション（スペース区切り）", "ID o menciones, separados por espacios", "ID ou mentions, séparés par des espaces"),
    "Minutes of timeout for the member (0 = none)": ("A tag némítása percben (0 = nincs)", "Timeout für das Mitglied in Minuten (0 = keiner)", "タイムアウトの分数（0 = なし）", "Minutos de silencio para el miembro (0 = ninguno)", "Minutes d'exclusion du membre (0 = aucune)"),
    "Name without the slash": ("Név perjel nélkül", "Name ohne Schrägstrich", "スラッシュなしの名前", "Nombre sin la barra", "Nom sans la barre oblique"),
    "One word or a short expression": ("Egy szó vagy rövid kifejezés", "Ein Wort oder ein kurzer Ausdruck", "単語または短い表現", "Una palabra o una expresión corta", "Un mot ou une courte expression"),
    "Only for the mention filter: how many are allowed?": ("Csak az említés szűrőhöz: hány engedélyezett?", "Nur für den Erwähnungsfilter: Wie viele sind erlaubt?", "メンションフィルター専用：許可する数", "Solo para el filtro de menciones: ¿cuántas se permiten?", "Seulement pour le filtre de mentions : combien sont permises ?"),
    "Only for the word filter: words, separated by commas": ("Csak a szószűrőhöz: szavak, vesszővel elválasztva", "Nur für den Wortfilter: Wörter, durch Kommas getrennt", "単語フィルター専用：カンマ区切りの単語", "Solo para el filtro de palabras: palabras separadas por comas", "Seulement pour le filtre de mots : mots séparés par des virgules"),
    "Send the answer in a box?": ("Keretes üzenetben (embed) válaszoljon?", "Antwort in einem Kasten senden?", "埋め込みで返信しますか？", "¿Enviar la respuesta en un recuadro?", "Envoyer la réponse dans un encadré ?"),
    "Short text in Discord's command list": ("Rövid szöveg a Discord parancslistájában", "Kurzer Text in Discords Befehlsliste", "コマンド一覧に表示される短い説明", "Texto corto en la lista de comandos de Discord", "Texte court dans la liste des commandes de Discord"),
    "Show the answer only to the member who used it?": ("Csak az lássa a választ, aki használta?", "Antwort nur der Person zeigen, die ihn benutzt?", "使った本人だけに表示しますか？", "¿Mostrar la respuesta solo a quien lo usa?", "Montrer la réponse seulement à la personne qui l'utilise ?"),
    "Title of the box": ("A keretes üzenet címe", "Titel des Kastens", "埋め込みのタイトル", "Título del recuadro", "Titre de l'encadré"),
    "What should be blocked?": ("Mit szűrjön?", "Was soll blockiert werden?", "何をブロックしますか？", "¿Qué se debe bloquear?", "Que faut-il bloquer ?"),
    "What the bot replies. {mention}, {server} and other variables work": ("A bot válasza. Használható: {mention}, {server} és más változók", "Die Antwort des Bots. {mention}, {server} und andere Variablen gehen", "ボットの返信。{mention} や {server} などの変数が使えます", "La respuesta del bot. Funcionan {mention}, {server} y otras variables", "La réponse du bot. {mention}, {server} et d'autres variables fonctionnent"),
    "Where to?": ("Hova?", "Wohin?", "移動先は？", "¿Adónde?", "Vers où ?"),
    "Which business?": ("Melyik vállalkozás?", "Welches Unternehmen?", "どのビジネス？", "¿Qué negocio?", "Quelle entreprise ?"),
    "Which command?": ("Melyik parancs?", "Welcher Befehl?", "どのコマンド？", "¿Qué comando?", "Quelle commande ?"),
    "Who? Coins in the bank are safe": ("Kivel? A bankban lévő érmék biztonságban vannak", "Wen? Münzen auf der Bank sind sicher", "誰に？銀行のコインは安全です", "¿A quién? Las monedas del banco están a salvo", "Qui ? Les pièces à la banque sont protégées"),
    "Your guess": ("A tipped", "Dein Tipp", "予想", "Tu respuesta", "Ta réponse"),
    "How many coins do you play with?": ("Hány érmével játszol?", "Mit wie vielen Münzen spielst du?", "何枚のコインで遊びますか？", "¿Con cuántas monedas juegas?", "Avec combien de pièces joues-tu ?"),
    "With how many coins? Leave it out to play without": ("Hány érmével? Hagyd ki, ha érme nélkül játszanál", "Mit wie vielen Münzen? Weglassen, um ohne zu spielen", "コインの枚数（省略するとコインなしで遊べます）", "¿Con cuántas monedas? Omítelo para jugar sin ellas", "Avec combien de pièces ? Laisse vide pour jouer sans"),
    "red, black, even, odd, 1-18, 19-36 or a number from 0 to 36": ("piros, fekete, páros, páratlan, 1-18, 19-36 vagy egy szám 0 és 36 között", "rot, schwarz, gerade, ungerade, 1-18, 19-36 oder eine Zahl von 0 bis 36", "赤、黒、偶数、奇数、1-18、19-36、または0〜36の数字", "rojo, negro, par, impar, 1-18, 19-36 o un número del 0 al 36", "rouge, noir, pair, impair, 1-18, 19-36 ou un nombre de 0 à 36"),
    "How many of the 16 fields hide a stone? More stones, bigger prizes": ("A 16 mező közül hány rejtsen követ? Több kő, nagyobb nyeremény", "Wie viele der 16 Felder verstecken einen Stein? Mehr Steine, größere Preise", "16マス中の石の数（多いほど賞品が大きくなります）", "¿Cuántas de las 16 casillas esconden una piedra? Más piedras, mejores premios", "Combien des 16 cases cachent une pierre ? Plus de pierres, plus gros gains"),
    "Whose games?": ("Kinek a játékai?", "Wessen Spiele?", "誰のゲーム？", "¿Los juegos de quién?", "Les jeux de qui ?"),
    "Why?": ("Miért?", "Warum?", "理由は？", "¿Por qué?", "Pourquoi ?"),
    "Yes = lock, no = open what was locked this way": ("Igen = lezárás, nem = az így lezártak megnyitása", "Ja = sperren, nein = so Gesperrtes öffnen", "はい＝ロック、いいえ＝解除", "Sí = bloquear, no = abrir lo que se bloqueó así", "Oui = verrouiller, non = rouvrir ce qui l'a été"),
    "Invite filter": ("Meghívó szűrő", "Einladungsfilter", "招待フィルター", "Filtro de invitaciones", "Filtre d'invitations"),
    "Link filter": ("Link szűrő", "Linkfilter", "リンクフィルター", "Filtro de enlaces", "Filtre de liens"),
    "Word filter": ("Tiltott szavak", "Wortfilter", "単語フィルター", "Filtro de palabras", "Filtre de mots"),
    "Spam filter": ("Spam szűrő", "Spamfilter", "スパムフィルター", "Filtro de spam", "Filtre anti-spam"),
    "Mention filter": ("Említés szűrő", "Erwähnungsfilter", "メンションフィルター", "Filtro de menciones", "Filtre de mentions"),
    "Bad language": ("Trágár szavak", "Schimpfwörter", "不適切な言葉", "Lenguaje ofensivo", "Langage grossier"),
    "🍋 Lemonade stand": ("🍋 Limonádés stand", "🍋 Limonadenstand", "🍋 レモネードスタンド", "🍋 Puesto de limonada", "🍋 Stand de limonade"),
    "🥐 Bakery": ("🥐 Pékség", "🥐 Bäckerei", "🥐 ベーカリー", "🥐 Panadería", "🥐 Boulangerie"),
    "🕹️ Gaming café": ("🕹️ Gamer kávézó", "🕹️ Gaming-Café", "🕹️ ゲームカフェ", "🕹️ Café gamer", "🕹️ Café gaming"),
    "⛏️ Diamond mine": ("⛏️ Gyémántbánya", "⛏️ Diamantmine", "⛏️ ダイヤモンド鉱山", "⛏️ Mina de diamantes", "⛏️ Mine de diamants"),
    "🎬 Film studio": ("🎬 Filmstúdió", "🎬 Filmstudio", "🎬 映画スタジオ", "🎬 Estudio de cine", "🎬 Studio de cinéma"),
    "🚀 Rocket company": ("🚀 Rakétagyár", "🚀 Raketenfirma", "🚀 ロケット会社", "🚀 Empresa de cohetes", "🚀 Entreprise de fusées"),
    "A first name": ("Egy keresztnév", "Ein Vorname", "名前", "Un nombre de pila", "Un prénom"),
    "Address of the page": ("Az oldal címe", "Adresse der Seite", "ページのアドレス", "Dirección de la página", "Adresse de la page"),
    "Another bot: a bot of this server or its ID (empty = this bot)": ("Másik bot: a szerver egyik botja vagy az ID-ja (üres = ez a bot)", "Ein anderer Bot: ein Bot dieses Servers oder seine ID (leer = dieser Bot)", "別のボット: このサーバーのボットか ID（空欄＝このボット）", "Otro bot: un bot de este servidor o su ID (vacío = este bot)", "Un autre bot : un bot du serveur ou son ID (vide = ce bot)"),
    "Artist": ("Előadó", "Künstler", "アーティスト", "Artista", "Artiste"),
    "At which hour? (0-23)": ("Hány órakor? (0-23)", "Um wie viel Uhr? (0-23)", "何時に？（0～23）", "¿A qué hora? (0-23)", "À quelle heure ? (0-23)"),
    "Best picture quality": ("Legjobb képminőség", "Beste Bildqualität", "最高画質", "Mejor calidad de imagen", "Meilleure qualité d'image"),
    "1 month": ("1 hónap", "1 Monat", "1 か月", "1 mes", "1 mois"),
    "1 year": ("1 év", "1 Jahr", "1 年", "1 año", "1 an"),
    "3 months": ("3 hónap", "3 Monate", "3 か月", "3 meses", "3 mois"),
    "6 months": ("6 hónap", "6 Monate", "6 か月", "6 meses", "6 mois"),
    "7 days": ("7 nap", "7 Tage", "7 日", "7 días", "7 jours"),
    "Albums": ("Albumok", "Alben", "アルバム", "Álbumes", "Albums"),
    "All time": ("Összes idő", "Gesamte Zeit", "全期間", "Todo el tiempo", "Depuis toujours"),
    "Artists": ("Előadók", "Künstler", "アーティスト", "Artistas", "Artistes"),
    "Songs": ("Számok", "Lieder", "曲", "Canciones", "Morceaux"),
    "Cake": ("Torta", "Kuchen", "ケーキ", "Tarta", "Gâteau"),
    "Gem": ("Drágakő", "Edelstein", "宝石", "Gema", "Gemme"),
    "Grass block": ("Füves blokk", "Grasblock", "草ブロック", "Bloque de hierba", "Bloc d'herbe"),
    "Heart": ("Szív", "Herz", "ハート", "Corazón", "Cœur"),
    "Pickaxe": ("Csákány", "Spitzhacke", "ツルハシ", "Pico", "Pioche"),
    "Potion": ("Bájital", "Trank", "ポーション", "Poción", "Potion"),
    "Star": ("Csillag", "Stern", "星", "Estrella", "Étoile"),
    "Sword": ("Kard", "Schwert", "剣", "Espada", "Épée"),
    "Guess the artist": ("Találd ki az előadót", "Errate den Künstler", "アーティスト当て", "Adivina el artista", "Devine l'artiste"),
    "Guess the number": ("Találd ki, melyik számra gondoltam", "Errate die Zahl", "数字当て", "Adivina el número", "Devine le nombre"),
    "Guess the song": ("Találd ki a zeneszámot", "Errate das Lied", "曲当て", "Adivina la canción", "Devine le morceau"),
    "Opinion": ("Vélemény", "Meinung", "意見", "Opinión", "Opinion"),
    "Server's own question": ("A szerver saját kérdése", "Eigene Frage des Servers", "サーバー独自の質問", "Pregunta propia del servidor", "Question du serveur"),
    "Trivia": ("Kvíz", "Trivia", "クイズ", "Trivia", "Quiz"),
    "Server language": ("A szerver nyelve", "Sprache des Servers", "サーバーの言語", "Idioma del servidor", "Langue du serveur"),
    "Channel (empty = this channel)": ("Csatorna (üres = ez a csatorna)", "Kanal (leer = dieser Kanal)", "チャンネル（空欄＝このチャンネル）", "Canal (vacío = este canal)", "Salon (vide = ce salon)"),
    "Color, for example #1f8a5b": ("Szín, például #1f8a5b", "Farbe, zum Beispiel #1f8a5b", "色（例: #1f8a5b）", "Color, por ejemplo #1f8a5b", "Couleur, par exemple #1f8a5b"),
    "Cover picture": ("Borítókép", "Coverbild", "ジャケット画像", "Imagen de portada", "Image de couverture"),
    "Domain or IP address": ("Domain vagy IP-cím", "Domain oder IP-Adresse", "ドメインまたは IP アドレス", "Dominio o dirección IP", "Domaine ou adresse IP"),
    "IP address or domain": ("IP-cím vagy domain", "IP-Adresse oder Domain", "IP アドレスまたはドメイン", "Dirección IP o dominio", "Adresse IP ou domaine"),
    "Empty = you": ("Üres = te", "Leer = du", "空欄＝自分", "Vacío = tú", "Vide = toi"),
    "Epic Games name": ("Epic Games név", "Epic-Games-Name", "Epic Games の名前", "Nombre de Epic Games", "Nom Epic Games"),
    "File format": ("Fájlformátum", "Dateiformat", "ファイル形式", "Formato del archivo", "Format du fichier"),
    "First emoji": ("Első emoji", "Erstes Emoji", "1 つ目の絵文字", "Primer emoji", "Premier emoji"),
    "Second emoji": ("Második emoji", "Zweites Emoji", "2 つ目の絵文字", "Segundo emoji", "Deuxième emoji"),
    "First member": ("Első tag", "Erstes Mitglied", "1 人目", "Primer miembro", "Premier membre"),
    "Second member (empty = you)": ("Második tag (üres = te)", "Zweites Mitglied (leer = du)", "2 人目（空欄＝自分）", "Segundo miembro (vacío = tú)", "Deuxième membre (vide = toi)"),
    "For example mc.hypixel.net": ("Például mc.hypixel.net", "Zum Beispiel mc.hypixel.net", "例: mc.hypixel.net", "Por ejemplo mc.hypixel.net", "Par exemple mc.hypixel.net"),
    "From, for example EUR or BTC": ("Miből, például EUR vagy BTC", "Von, zum Beispiel EUR oder BTC", "換算元（例: EUR、BTC）", "De, por ejemplo EUR o BTC", "De, par exemple EUR ou BTC"),
    "To, for example HUF": ("Mire, például HUF", "In, zum Beispiel HUF", "換算先（例: HUF）", "A, por ejemplo HUF", "Vers, par exemple HUF"),
    "GitHub name": ("GitHub név", "GitHub-Name", "GitHub の名前", "Nombre de GitHub", "Nom GitHub"),
    "How long?": ("Mennyi idő?", "Welcher Zeitraum?", "期間", "¿Cuánto tiempo?", "Quelle durée ?"),
    "How many entries does the bonus role get?": ("Hány esélyt kapjon a bónusz rang?", "Wie viele Lose bekommt die Bonusrolle?", "ボーナスロールの口数", "¿Cuántas entradas recibe el rol de bonificación?", "Combien de chances pour le rôle bonus ?"),
    "How many new winners?": ("Hány új nyertes legyen?", "Wie viele neue Gewinner?", "新しい当選者の人数", "¿Cuántos ganadores nuevos?", "Combien de nouveaux gagnants ?"),
    "How many winners?": ("Hány nyertes legyen?", "Wie viele Gewinner?", "当選者の人数", "¿Cuántos ganadores?", "Combien de gagnants ?"),
    "How much?": ("Mennyi?", "Wie viel?", "金額", "¿Cuánto?", "Combien ?"),
    "Language": ("Nyelv", "Sprache", "言語", "Idioma", "Langue"),
    "Language of the line (empty = the server's language)": ("A duma nyelve (üres = a szerver nyelve)", "Sprache des Spruchs (leer = Sprache des Servers)", "言語（空欄＝サーバーの言語）", "Idioma de la frase (vacío = el del servidor)", "Langue de la phrase (vide = celle du serveur)"),
    "Language of the voice (empty = the server's language)": ("A hang nyelve (üres = a szerver nyelve)", "Sprache der Stimme (leer = Sprache des Servers)", "音声の言語（空欄＝サーバーの言語）", "Idioma de la voz (vacío = el del servidor)", "Langue de la voix (vide = celle du serveur)"),
    "Light background": ("Világos háttér", "Heller Hintergrund", "明るい背景", "Fondo claro", "Fond clair"),
    "Link of a picture (https://)": ("Kép linkje (https://)", "Link eines Bildes (https://)", "画像のリンク（https://）", "Enlace de una imagen (https://)", "Lien d'une image (https://)"),
    "Link of the new picture (https://)": ("Az új kép linkje (https://)", "Link des neuen Bildes (https://)", "新しい画像のリンク（https://）", "Enlace de la nueva imagen (https://)", "Lien de la nouvelle image (https://)"),
    "Lowest age of the account in days": ("Legalább ennyi napos fiók kell", "Mindestalter des Kontos in Tagen", "アカウントの最低日数", "Antigüedad mínima de la cuenta en días", "Âge minimum du compte en jours"),
    "Lowest level to join": ("Legalább ez a szint kell", "Mindestlevel", "参加に必要なレベル", "Nivel mínimo para participar", "Niveau minimum pour participer"),
    "Lowest number of days on this server": ("Legalább ennyi napja a szerveren", "Mindestanzahl Tage auf diesem Server", "サーバー参加からの最低日数", "Días mínimos en este servidor", "Nombre minimum de jours sur ce serveur"),
    "Members with this role can't join": ("Ezzel a ranggal nem lehet jelentkezni", "Mitglieder mit dieser Rolle können nicht mitmachen", "このロールの人は参加不可", "Los miembros con este rol no pueden participar", "Les membres avec ce rôle ne peuvent pas participer"),
    "Only members with this role can join": ("Csak ezzel a ranggal lehet jelentkezni", "Nur Mitglieder mit dieser Rolle können mitmachen", "このロールの人だけ参加可能", "Solo pueden participar los miembros con este rol", "Seuls les membres avec ce rôle peuvent participer"),
    "Mention this role": ("Ezt a rangot említi meg", "Diese Rolle erwähnen", "このロールにメンション", "Menciona este rol", "Mentionne ce rôle"),
    "Minecraft name": ("Minecraft név", "Minecraft-Name", "Minecraft の名前", "Nombre de Minecraft", "Nom Minecraft"),
    "Name of the game": ("A játék neve", "Name des Spiels", "ゲーム名", "Nombre del juego", "Nom du jeu"),
    "New duration from now (for example 2h)": ("Új időtartam mostantól (például 2h)", "Neue Dauer ab jetzt (zum Beispiel 2h)", "今からの新しい期間（例: 2h）", "Nueva duración desde ahora (por ejemplo 2h)", "Nouvelle durée à partir de maintenant (par exemple 2h)"),
    "New prize": ("Új nyeremény", "Neuer Gewinn", "新しい賞品", "Nuevo premio", "Nouveau lot"),
    "New text": ("Új szöveg", "Neuer Text", "新しい文章", "Nuevo texto", "Nouveau texte"),
    "On or off": ("Be vagy ki", "An oder aus", "オンまたはオフ", "Activado o desactivado", "Activé ou désactivé"),
    "One coin (empty = the ten best known)": ("Egy kripto (üres = a tíz legismertebb)", "Ein Coin (leer = die zehn bekanntesten)", "1 種類（空欄＝主要 10 種）", "Una moneda (vacío = las diez más conocidas)", "Une crypto (vide = les dix plus connues)"),
    "Only in this channel: commands and notifications (empty = the whole server)": ("Csak ebben a csatornában: parancsok és értesítések (üres = az egész szerver)", "Nur in diesem Kanal: Befehle und Benachrichtigungen (leer = ganzer Server)", "このチャンネルだけ: コマンドと通知（空欄＝サーバー全体）", "Solo en este canal: comandos y avisos (vacío = todo el servidor)", "Seulement dans ce salon : commandes et notifications (vide = tout le serveur)"),
    "Only the sound": ("Csak a hangja", "Nur der Ton", "音声のみ", "Solo el sonido", "Seulement le son"),
    "Only this game": ("Csak ez a játék", "Nur dieses Spiel", "このゲームのみ", "Solo este juego", "Seulement ce jeu"),
    "Only this member (empty = everybody)": ("Csak ez a tag (üres = mindenki)", "Nur dieses Mitglied (leer = alle)", "このメンバーのみ（空欄＝全員）", "Solo este miembro (vacío = todos)", "Seulement ce membre (vide = tous)"),
    "Only this season": ("Csak ez a szezon", "Nur diese Saison", "今シーズンのみ", "Solo esta temporada", "Seulement cette saison"),
    "Picture (empty = random)": ("Kép (üres = véletlen)", "Bild (leer = zufällig)", "画像（空欄＝ランダム）", "Imagen (vacío = al azar)", "Image (vide = au hasard)"),
    "Profile link, custom name or Steam ID": ("Profil linkje, egyedi név vagy Steam ID", "Profil-Link, eigener Name oder Steam-ID", "プロフィールのリンク、カスタム名、Steam ID", "Enlace del perfil, nombre personalizado o Steam ID", "Lien du profil, nom personnalisé ou Steam ID"),
    "Say it in your voice channel": ("Felolvasás a hangcsatornádban", "In deinem Sprachkanal vorlesen", "ボイスチャンネルで読み上げる", "Dilo en tu canal de voz", "Le dire dans ton salon vocal"),
    "Send the winners a direct message": ("A nyertesek privát üzenetet is kapnak", "Den Gewinnern eine Direktnachricht senden", "当選者に DM を送る", "Envía un mensaje directo a los ganadores", "Envoie un message privé aux gagnants"),
    "Show the details of one command": ("Egy parancs részletei", "Details zu einem Befehl anzeigen", "コマンドの詳細を表示", "Muestra los detalles de un comando", "Affiche les détails d'une commande"),
    "Sound or video file (empty = the running song)": ("Hang- vagy videófájl (üres = a most szóló zene)", "Ton- oder Videodatei (leer = das laufende Lied)", "音声・動画ファイル（空欄＝再生中の曲）", "Archivo de sonido o vídeo (vacío = la canción actual)", "Fichier audio ou vidéo (vide = le morceau en cours)"),
    "Text above it (empty = in the server's language)": ("Felső szöveg (üres = a szerver nyelvén)", "Text darüber (leer = in der Sprache des Servers)", "上の文字（空欄＝サーバーの言語）", "Texto de arriba (vacío = en el idioma del servidor)", "Texte du dessus (vide = dans la langue du serveur)"),
    "Text under the prize": ("Szöveg a nyeremény alatt", "Text unter dem Gewinn", "賞品の下の文章", "Texto bajo el premio", "Texte sous le lot"),
    "The encoded text": ("A kódolt szöveg", "Der kodierte Text", "変換済みの文字", "El texto codificado", "Le texte encodé"),
    "The lines, use | for a new line": ("A sorok, új sorhoz használj | jelet", "Die Zeilen, | für eine neue Zeile", "歌詞（改行は |）", "Los versos, usa | para una línea nueva", "Les paroles, | pour une nouvelle ligne"),
    "The quote": ("Az idézet", "Das Zitat", "引用文", "La cita", "La citation"),
    "The right answer (empty = everybody can say their opinion)": ("A helyes válasz (üres = mindenki elmondhatja a véleményét)", "Die richtige Antwort (leer = alle sagen ihre Meinung)", "正解（空欄＝自由に意見）", "La respuesta correcta (vacío = todos opinan)", "La bonne réponse (vide = chacun donne son avis)"),
    "The way it looks on a phone": ("Ahogy telefonon látszik", "So wie es auf dem Handy aussieht", "スマホ表示", "Como se ve en un móvil", "Comme sur un téléphone"),
    "This role gets more entries": ("Ez a rang több esélyt kap", "Diese Rolle bekommt mehr Lose", "このロールは口数が増える", "Este rol recibe más entradas", "Ce rôle a plus de chances"),
    "Title of the song": ("A szám címe", "Titel des Liedes", "曲名", "Título de la canción", "Titre du morceau"),
    "What can be won?": ("Mi a nyeremény?", "Was kann man gewinnen?", "賞品", "¿Qué se puede ganar?", "Que peut-on gagner ?"),
    "What should be said?": ("Mit olvassak fel?", "Was soll vorgelesen werden?", "読み上げる内容", "¿Qué hay que decir?", "Que faut-il dire ?"),
    "What was achieved?": ("Mi sikerült?", "Was wurde erreicht?", "達成した内容", "¿Qué se ha logrado?", "Qu'est-ce qui a été accompli ?"),
    "What?": ("Mi?", "Was?", "種類", "¿Qué?", "Quoi ?"),
    "Where should it be posted?": ("Hova kerüljön?", "Wo soll es gepostet werden?", "投稿先", "¿Dónde se publica?", "Où le publier ?"),
    "Where should joins be posted?": ("Hova kerüljenek a belépések?", "Wo sollen Beitritte gepostet werden?", "参加通知の投稿先", "¿Dónde se publican las entradas?", "Où publier les arrivées ?"),
    "Which code?": ("Melyik kódolás?", "Welcher Code?", "変換方式", "¿Qué código?", "Quel code ?"),
    "Which country's calendar?": ("Melyik ország naptára?", "Kalender welches Landes?", "どの国の暦？", "¿El calendario de qué país?", "Le calendrier de quel pays ?"),
    "Which giveaway?": ("Melyik nyereményjáték?", "Welches Gewinnspiel?", "どの企画？", "¿Qué sorteo?", "Quel concours ?"),
    "Which kind? (empty = random)": ("Melyik fajta? (üres = véletlen)", "Welche Art? (leer = zufällig)", "種類（空欄＝ランダム）", "¿Qué tipo? (vacío = al azar)", "Quel type ? (vide = au hasard)"),
    "Which member?": ("Melyik tag?", "Welches Mitglied?", "どのメンバー？", "¿Qué miembro?", "Quel membre ?"),
    "Who do you want to marry?": ("Kinek a kezét kéred meg?", "Wen möchtest du heiraten?", "誰と結婚したい？", "¿Con quién quieres casarte?", "Avec qui veux-tu te marier ?"),
    "Who is it for?": ("Kinek szól?", "Für wen ist es?", "誰に？", "¿Para quién es?", "Pour qui ?"),
    "Who?": ("Ki?", "Wer?", "誰？", "¿Quién?", "Qui ?"),
    "Whose invites? (empty = yours)": ("Kinek a meghívásai? (üres = a tieid)", "Wessen Einladungen? (leer = deine)", "誰の招待？（空欄＝自分）", "¿Invitaciones de quién? (vacío = las tuyas)", "Les invitations de qui ? (vide = les tiennes)"),
    "Winners get this role": ("A nyertesek ezt a rangot kapják", "Gewinner bekommen diese Rolle", "当選者に付くロール", "Los ganadores reciben este rol", "Les gagnants reçoivent ce rôle"),
    "Your Last.fm name": ("A Last.fm neved", "Dein Last.fm-Name", "Last.fm の名前", "Tu nombre de Last.fm", "Ton nom Last.fm"),
    "Your first name": ("A keresztneved", "Dein Vorname", "あなたの名前", "Tu nombre de pila", "Ton prénom"),
    "Your question": ("A kérdésed", "Deine Frage", "質問", "Tu pregunta", "Ta question"),
    "Your text": ("A szöveged", "Dein Text", "文章", "Tu texto", "Ton texte"),
    "owner/repository or a link": ("tulajdonos/tároló vagy egy link", "Besitzer/Repository oder ein Link", "所有者/リポジトリ、またはリンク", "propietario/repositorio o un enlace", "propriétaire/dépôt ou un lien"),
    "For example 30m, 12h, 7d or 2w": ("Például 30m, 12h, 7d vagy 2w", "Zum Beispiel 30m, 12h, 7d oder 2w", "例：30m、12h、7d、2w", "Por ejemplo 30m, 12h, 7d o 2w", "Par exemple 30m, 12h, 7d ou 2w"),
    "Only for “Members of a role”": ("Csak az „Egy rang tagjai” választásnál", "Nur für „Mitglieder einer Rolle“", "「ロールのメンバー」用", "Solo para «Miembros de un rol»", "Seulement pour « Membres d'un rôle »"),
    "For example #ff8800": ("Például #ff8800", "Zum Beispiel #ff8800", "例：#ff8800", "Por ejemplo #ff8800", "Par exemple #ff8800"),
    "Show its members separately": ("A tagjai külön látszanak", "Mitglieder getrennt anzeigen", "メンバーを分けて表示", "Mostrar a sus miembros por separado", "Afficher ses membres séparément"),
    "Everyone can mention it": ("Bárki megemlítheti", "Alle können sie erwähnen", "誰でもメンションできる", "Cualquiera puede mencionarlo", "Tout le monde peut le mentionner"),
    "New name": ("Új név", "Neuer Name", "新しい名前", "Nuevo nombre", "Nouveau nom"),
    "Where the panel goes": ("Ide kerül a panel", "Hier kommt das Panel hin", "パネルを置くチャンネル", "Dónde va el panel", "Où va le panneau"),
    "What verified members get (empty = a new role)": ("Ezt kapják a verifikált tagok (üres = új rang)", "Das bekommen verifizierte Mitglieder (leer = neue Rolle)", "認証後に付くロール（空欄＝新規作成）", "Lo que reciben los verificados (vacío = rol nuevo)", "Ce que reçoivent les membres vérifiés (vide = nouveau rôle)"),
    "Give": ("Adás", "Geben", "付ける", "Dar", "Donner"),
    "Take": ("Elvétel", "Nehmen", "外す", "Quitar", "Retirer"),
    "Everyone except bots": ("Mindenki, a botok nélkül", "Alle außer Bots", "ボット以外の全員", "Todos menos los bots", "Tout le monde sauf les bots"),
    "Bots": ("Botok", "Bots", "ボット", "Bots", "Bots"),
    "Members of a role": ("Egy rang tagjai", "Mitglieder einer Rolle", "ロールのメンバー", "Miembros de un rol", "Membres d'un rôle"),
    "One click": ("Egy gombnyomás", "Ein Klick", "ワンクリック", "Un clic", "Un clic"),
    "Code from a picture": ("Kód egy képről", "Code aus einem Bild", "画像のコード", "Código de una imagen", "Code sur une image"),
    "Small sum": ("Egyszerű számolás", "Kleine Rechnung", "簡単な計算", "Suma sencilla", "Petit calcul"),
}

# Descriptions exist in more languages than the replies do; anything missing falls back to English.
COMMAND_LOCALES = {Locale.hungarian: "hu", Locale.american_english: "en", Locale.british_english: "en",
                   Locale.german: "de", Locale.japanese: "ja", Locale.french: "fr", Locale.spain_spanish: "es"}
if hasattr(Locale, "latin_american_spanish"):
    COMMAND_LOCALES[Locale.latin_american_spanish] = "es"


def meta_text(text: str, lang: str, name: str = "") -> str:
    """The description of a parameter in the server's language, for /help."""
    if text in META_TEXTS:
        return text if lang == "en" else META_TEXTS[text][("hu", "de", "ja", "es", "fr").index(lang)]
    values = PARAMETER_DESCRIPTIONS.get(name) or (EMPTY_DESCRIPTIONS.get(name) if text == "…" else None) or {}
    return values.get(lang) or values.get("en") or text


class CommandTranslator(app_commands.Translator):
    """Slash metadata follows the client's locale; replies follow guild language."""

    async def translate(self, string: app_commands.locale_str, locale: Locale,
                        context: app_commands.TranslationContext) -> str | None:
        language = COMMAND_LOCALES.get(locale)
        if language is None:
            return None
        key = string.extras.get("i18n_key")
        if key in STRINGS:
            return STRINGS[key].get(language, STRINGS[key]["en"])
        # Descriptions follow the viewer's client locale rather than guild language.
        if context.location in (app_commands.TranslationContextLocation.command_description,
                                app_commands.TranslationContextLocation.group_description):
            cmd = context.data
            name = getattr(cmd, "qualified_name", None) or getattr(cmd, "name", "")
            values = EXTENDED_DESCRIPTIONS.get(name) or CATALOG_DESCRIPTIONS.get(name)
            if values:
                if isinstance(values, dict):
                    return values.get(language) or values.get("en") or ""
                return values[1 if language == "hu" else 0]
        if context.location == app_commands.TranslationContextLocation.parameter_description:
            parameter_name = getattr(context.data, "name", "")
            values = PARAMETER_DESCRIPTIONS.get(parameter_name) or (EMPTY_DESCRIPTIONS.get(parameter_name) if string.message == "…" else None)
            if values and string.message not in META_TEXTS:
                return values.get(language) or values.get("en")
        if string.message in META_TEXTS and language != "en":
            return META_TEXTS[string.message][("hu", "de", "ja", "es", "fr").index(language)]
        return None
