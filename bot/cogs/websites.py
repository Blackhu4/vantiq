"""/website - look at a page inside Discord, ping, IP data - and /download for videos and sound."""
from __future__ import annotations

import asyncio
import html
import io
import logging
import re
import time
from urllib.parse import quote, urljoin, urlsplit

import discord
from discord import app_commands
from discord.ext import commands

from bot.core.bot import CommunityBot
from bot.core.reply_language import literal
from bot.core.texts import speaker
from bot.core.utils import create_embed
from bot.services import downloads, webdata
from bot.services.webdata import WebError, get_json

logger = logging.getLogger("bot.websites")
BLUE = 0x2BA5B3
TEXT = speaker({
    "adult": ("This page can only be shown in an age-restricted channel.", "Ezt az oldalt csak korhatáros csatornában lehet megnézni.", "Diese Seite kann nur in einem altersbeschränkten Kanal gezeigt werden.", "このページは年齢制限チャンネルでのみ表示できます。"),
    "open": ("Open", "Megnyitás", "Öffnen", "開く"), "small": ("If the picture is still loading, use the command again in a few seconds.", "Ha a kép még töltődik, pár másodperc múlva futtasd újra a parancsot.",
                                                             "Falls das Bild noch lädt, nutze den Befehl in ein paar Sekunden noch einmal.", "画像が読み込み中の場合は、数秒後にもう一度お試しください。"),
    "ping": ("Ping of {host}", "{host} pingje", "Ping von {host}", "{host} のping"), "avg": ("Average", "Átlag", "Durchschnitt", "平均"), "best": ("Fastest", "Leggyorsabb", "Schnellster", "最速"), "lost": ("Lost", "Elveszett", "Verloren", "損失"),
    "nopong": ("🔴 **{host}** doesn't answer.", "🔴 **{host}** nem válaszol.", "🔴 **{host}** antwortet nicht.", "🔴 **{host}** は応答しません。"),
    "country": ("Country", "Ország", "Land", "国"), "region": ("Region", "Régió", "Region", "地域"), "isp": ("Provider", "Szolgáltató", "Anbieter", "プロバイダー"), "zone": ("Time zone", "Időzóna", "Zeitzone", "タイムゾーン"),
    "rough": ("The place is only an estimate and says nothing about a home address.", "A hely csak becslés, lakcímet nem mutat.", "Der Ort ist nur eine Schätzung und zeigt keine Adresse.", "場所は推定で、住所はわかりません。"),
    "site": ("I can't download from this site. It works with YouTube, TikTok, Instagram, X, Reddit, SoundCloud, Twitch clips, Vimeo, Facebook and a few others.",
             "Erről az oldalról nem tudok letölteni. Ezekkel megy: YouTube, TikTok, Instagram, X, Reddit, SoundCloud, Twitch klipek, Vimeo, Facebook és még pár.",
             "Von dieser Seite kann ich nicht herunterladen. Es geht mit YouTube, TikTok, Instagram, X, Reddit, SoundCloud, Twitch-Clips, Vimeo, Facebook und einigen mehr.",
             "このサイトからはダウンロードできません。YouTube、TikTok、Instagram、X、Reddit、SoundCloud、Twitchクリップ、Vimeo、Facebookなどに対応しています。"),
    "page": ("I found no video or sound here. I can use YouTube, TikTok, Instagram and a few other sites, a direct link to a file (for example `.mp4`), the Internet Archive and Wikimedia Commons.",
             "Itt nem találtam videót vagy hangot. Ezekkel megy: YouTube, TikTok, Instagram és még pár oldal, közvetlen link egy fájlra (például `.mp4`), Internet Archive és Wikimedia Commons.",
             "Hier habe ich kein Video und keinen Ton gefunden. Es geht mit YouTube, TikTok, Instagram und einigen mehr, direkten Links zu Dateien (zum Beispiel `.mp4`), dem Internet Archive und Wikimedia Commons.",
             "動画や音声が見つかりません。YouTube、TikTok、Instagramなどのサイト、ファイルへの直接リンク（`.mp4` など）、Internet Archive、Wikimedia Commonsに対応しています。"),
    "licence": ("This file has no free licence, so I can't download it.", "Ennek a fájlnak nincs szabad licence, ezért nem tölthetem le.", "Diese Datei hat keine freie Lizenz, daher kann ich sie nicht herunterladen.", "このファイルは自由なライセンスではないため、ダウンロードできません。"),
    "licensed": ("Licence: {x}", "Licenc: {x}", "Lizenz: {x}", "ライセンス：{x}"),
    "long": ("This is a live stream or longer than 15 minutes.", "Ez élő adás, vagy hosszabb 15 percnél.", "Das ist ein Livestream oder länger als 15 Minuten.", "ライブ配信、または15分を超えています。"),
    "blocked": ("The site doesn't let me in right now. Try again later.", "Az oldal most nem enged be. Próbáld újra később.", "Die Seite lässt mich gerade nicht rein. Versuche es später noch einmal.", "現在サイトにアクセスできません。しばらくしてからお試しください。"),
    "private": ("This is private or needs a sign-in, so I can't download it.", "Ez privát, vagy bejelentkezés kell hozzá, ezért nem tudom letölteni.", "Das ist privat oder braucht eine Anmeldung, daher kann ich es nicht herunterladen.", "非公開またはログインが必要なため、ダウンロードできません。"),
    "big": ("The file is too big for this server ({mb} MB). Try a lower quality or only the audio.", "A fájl túl nagy ehhez a szerverhez ({mb} MB). Próbáld kisebb minőségben vagy csak hanggal.",
            "Die Datei ist zu groß für diesen Server ({mb} MB). Versuche eine niedrigere Qualität oder nur Ton.", "ファイルがこのサーバーの上限（{mb} MB）を超えています。画質を下げるか音声のみにしてください。"),
    "failed": ("The download didn't work. Check the link and try again.", "Nem sikerült a letöltés. Nézd meg a linket, és próbáld újra.", "Der Download hat nicht geklappt. Prüfe den Link und versuche es noch einmal.", "ダウンロードできませんでした。リンクを確認してもう一度お試しください。"),
    "busy": ("Two downloads are running already. Try again in a minute.", "Már két letöltés fut. Próbáld újra egy perc múlva.", "Es laufen schon zwei Downloads. Versuche es in einer Minute noch einmal.", "すでに2件ダウンロード中です。1分後にお試しください。"),
    "form": ("This format doesn't fit: {f} is for {kind}.", "Ez a formátum nem jó ide, a(z) {f} ehhez való: {kind}", "Dieses Format passt nicht: {f} ist für {kind}.", "この形式は使えません：{f} は{kind}用です。"),
    "audio": ("audio", "hang", "Ton", "音声"), "video": ("video", "videó", "Video", "動画"),
})


def head(page: str, name: str) -> str:
    """The content of a <meta> tag."""
    for tag in re.findall(r"<meta\b[^>]*>", page[:300_000], re.I):
        if re.search(rf"""(?:name|property)\s*=\s*["']{re.escape(name)}["']""", tag, re.I):
            found = re.search(r"""content\s*=\s*(["'])(.*?)\1""", tag, re.I | re.S)
            if found:
                return html.unescape(found[2]).strip()
    return ""


class WebsitesCog(commands.Cog, name="Weboldalak"):
    """Weboldalak megnézése, letöltése és hálózati eszközök."""

    website = app_commands.Group(name="website", description="Look at websites or ping them.")

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot

    async def start(self, interaction: discord.Interaction) -> str:
        lang = await self.bot.db.get_language(interaction.guild_id)
        await interaction.response.defer()
        return lang

    async def check(self, interaction: discord.Interaction, lang: str, client: object, host: str) -> bool:
        channel = interaction.channel
        safe = bool(getattr(channel, "is_nsfw", lambda: False)()) or not await webdata.adult(client, host)  # type: ignore[arg-type]
        if not safe:
            await interaction.followup.send(TEXT(lang, "adult"), ephemeral=True)
        return safe

    @website.command(name="view", description="A picture of a website, without leaving Discord.")
    @app_commands.describe(url="Address of the page", mobile="The way it looks on a phone")
    @app_commands.checks.cooldown(3, 30)
    async def view(self, interaction: discord.Interaction, url: app_commands.Range[str, 4, 500], mobile: bool = False) -> None:
        lang = await self.start(interaction)
        async with webdata.session() as client:
            final, kind, data = await webdata.fetch(client, url, 6_000_000)
            host = urlsplit(final).hostname or ""
            if not await self.check(interaction, lang, client, host):
                return
        page = data.decode("utf-8", "replace") if "html" in kind else ""
        title = re.search(r"<title[^>]*>(.*?)</title>", page, re.I | re.S)
        embed = create_embed(title=(head(page, "og:title") or (html.unescape(title[1]).strip() if title else "") or host)[:250], color=BLUE, description=(head(page, "og:description") or head(page, "description"))[:600] or None)
        embed.set_author(name=host)
        embed.set_footer(text=TEXT(lang, "small"))
        size = "width/600/viewportWidth/420/crop/1000" if mobile else "width/1200/crop/800"
        try:
            shot = await get_json(self.bot.session, f"https://image.thum.io/get/{size}/noanimate/{quote(final, safe=':/?&=%#')}", keep=300, body=False)
        except WebError:
            shot = b""
        files = []
        if shot[:4] in (b"\x89PNG", b"RIFF", b"GIF8") or shot[:3] == b"\xff\xd8\xff":
            files = [discord.File(io.BytesIO(shot), "page.png")]
            embed.set_image(url="attachment://page.png")
        elif head(page, "og:image").startswith(("https://", "/")):
            embed.set_image(url=urljoin(final, head(page, "og:image"))[:1000])
        view = discord.ui.View()
        view.add_item(discord.ui.Button(label=TEXT(lang, "open"), url=final[:512]))
        with literal():
            await interaction.followup.send(embed=embed, view=view, files=files)

    @website.command(name="ping", description="Does a server answer, and how fast?")
    @app_commands.describe(address="Domain or IP address")
    @app_commands.checks.cooldown(3, 20)
    async def ping(self, interaction: discord.Interaction, address: app_commands.Range[str, 4, 200]) -> None:
        lang = await self.start(interaction)
        host = urlsplit(webdata.address(address)).hostname or ""
        ip = await webdata.resolve(host)
        times: list[float] = []
        port = 443
        for attempt in range(4):
            begin = time.perf_counter()
            try:
                _, writer = await asyncio.wait_for(asyncio.open_connection(ip, port), 3)
                times.append((time.perf_counter() - begin) * 1000)
                writer.close()
            except (OSError, asyncio.TimeoutError):
                if attempt == 0:
                    port = 80   # no https there: try plain http
        if not times:
            await interaction.followup.send(TEXT(lang, "nopong", host=host))
            return
        embed = create_embed(title="🏓 " + TEXT(lang, "ping", host=host), color=BLUE)
        for key, value in (("avg", f"{sum(times) / len(times):.0f} ms"), ("best", f"{min(times):.0f} ms"), ("lost", f"{4 - len(times)} / 4")):
            embed.add_field(name=TEXT(lang, key), value=value)
        embed.set_footer(text=f"{ip} · TCP {port}")
        with literal():
            await interaction.followup.send(embed=embed)

    @website.command(name="ip", description="Country and provider of an IP address or domain.")
    @app_commands.describe(address="IP address or domain")
    @app_commands.checks.cooldown(3, 20)
    async def ip(self, interaction: discord.Interaction, address: app_commands.Range[str, 4, 200]) -> None:
        lang = await self.start(interaction)
        text = address.strip()
        ip = text if webdata.public(text) else await webdata.resolve(urlsplit(webdata.address(text)).hostname or "")
        data = await get_json(self.bot.session, f"https://ipwho.is/{ip}", keep=3600)
        if not data.get("success"):
            raise WebError("missing")
        line = data.get("connection") or {}
        embed = create_embed(title=ip, color=BLUE)
        for key, value in (("country", f"{(data.get('flag') or {}).get('emoji', '')} {data.get('country', '?')}".strip()), ("region", data.get("region")), ("isp", line.get("isp") or line.get("org")), ("zone", (data.get("timezone") or {}).get("id"))):
            if value:
                embed.add_field(name=TEXT(lang, key), value=str(value)[:200])
        if line.get("asn"):
            embed.add_field(name="ASN", value=f"AS{line['asn']}")
        embed.set_footer(text=f"ipwho.is · {TEXT(lang, 'rough')}")
        with literal():
            await interaction.followup.send(embed=embed)

    @app_commands.command(name="download", description="Download a video or its sound from YouTube, TikTok, Instagram and other sites.")
    @app_commands.describe(url="Link of the video", quality="Best picture quality", audio="Only the sound", format="File format")
    @app_commands.choices(quality=[app_commands.Choice(name=n, value=v) for n, v in (("1080p", 1080), ("720p", 720), ("480p", 480), ("360p", 360), ("240p", 240))],
                          format=[app_commands.Choice(name=f.upper(), value=f) for f in (*downloads.VIDEO, *downloads.AUDIO)])
    @app_commands.checks.cooldown(2, 60)
    async def download(self, interaction: discord.Interaction, url: app_commands.Range[str, 8, 500], quality: app_commands.Choice[int] | None = None, audio: bool = False, format: app_commands.Choice[str] | None = None) -> None:
        lang = await self.bot.db.get_language(interaction.guild_id)
        form = format.value if format else "mp3" if audio else "mp4"
        if audio and form in downloads.VIDEO:
            with literal():
                await interaction.response.send_message(TEXT(lang, "form", f=form.upper(), kind=TEXT(lang, "video")), ephemeral=True)
            return
        address, height, limit, note = webdata.address(url), quality.value if quality else None, interaction.filesize_limit, ""
        await interaction.response.defer()
        try:
            if downloads.on_site(address):
                music = self.bot.get_cog("Zene")
                if music is None:   # the music part has the settings for these sites
                    raise downloads.DownloadError("failed")
                name, data = await downloads.from_site(music.youtube, address, form, height or 720, limit - 200_000)
            else:
                source = await downloads.find(self.bot.session, address, form in downloads.AUDIO)
                name, data = await downloads.media(source, form, height, limit - 200_000)
                if source.license:   # free licences ask for the author, the licence and the source
                    line = " · ".join(x for x in (f"**{discord.utils.escape_markdown(source.title)}**", discord.utils.escape_markdown(source.author), TEXT(lang, "licensed", x=source.license)) if x)
                    note = f"{line}\n<{source.page}>"
        except (downloads.DownloadError, WebError) as exc:
            kind = exc.kind if isinstance(exc, downloads.DownloadError) else "failed"
            with literal():
                await interaction.followup.send("❌ " + TEXT(lang, kind, **({"mb": limit // 1048576} if kind == "big" else {})), ephemeral=True)
            return
        with literal():
            await interaction.followup.send(note, file=discord.File(io.BytesIO(data), name), allowed_mentions=discord.AllowedMentions.none())


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(WebsitesCog(bot))
