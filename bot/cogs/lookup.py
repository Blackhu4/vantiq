"""/lookup - money and crypto, GitHub, Steam, Fortnite, Hypixel and Last.fm."""
from __future__ import annotations

import html
import logging
import math
import re
from datetime import datetime
from typing import Any
from xml.etree import ElementTree

import discord
from discord import app_commands
from discord.ext import commands

from bot.cogs.minecraft import profile
from bot.core.bot import CommunityBot
from bot.core.reply_language import literal
from bot.core.texts import speaker, web_problem
from bot.core.utils import create_embed
from bot.services.webdata import WebError, get_json
from config import Config

logger = logging.getLogger("bot.lookup")
esc = discord.utils.escape_markdown
COINS = {"BTC": "bitcoin", "ETH": "ethereum", "LTC": "litecoin", "XRP": "ripple", "SOL": "solana", "DOGE": "dogecoin", "ADA": "cardano", "BNB": "binancecoin", "DOT": "polkadot", "TRX": "tron", "XMR": "monero",
         "BCH": "bitcoin-cash", "LINK": "chainlink", "AVAX": "avalanche-2", "TON": "the-open-network", "SHIB": "shiba-inu", "USDT": "tether", "USDC": "usd-coin", "XLM": "stellar", "UNI": "uniswap", "ATOM": "cosmos"}
MONEY = ("EUR", "HUF", "USD", "GBP", "CHF", "CZK", "PLN", "RON", "SEK", "NOK", "DKK", "TRY", "JPY", "CNY", "KRW", "INR", "AUD", "CAD", "NZD", "BRL", "MXN", "ZAR", "SGD", "HKD", "ILS", "ISK", "THB", "IDR", "MYR", "PHP")
TEXT = speaker({
    "code": ("I don't know this currency: {c}. Examples: EUR, HUF, USD, BTC, LTC.", "Ezt a pénznemet nem ismerem: {c}. Például: EUR, HUF, USD, BTC, LTC.", "Diese Währung kenne ich nicht: {c}. Beispiele: EUR, HUF, USD, BTC, LTC.", "この通貨はわかりません：{c}。例：EUR、HUF、USD、BTC、LTC"),
    "rate": ("1 {a} = {n} {b}", "1 {a} = {n} {b}", "1 {a} = {n} {b}", "1 {a} = {n} {b}"),
    "ecb": ("Daily rates of the European Central Bank", "Az Európai Központi Bank napi árfolyama", "Tageskurse der Europäischen Zentralbank", "欧州中央銀行の日次レート"),
    "crypto": ("Crypto prices", "Kripto árfolyamok", "Krypto-Kurse", "暗号資産の価格"),
    "notadvice": ("Only information, not financial advice.", "Csak tájékoztatás, nem pénzügyi tanács.", "Nur zur Information, keine Finanzberatung.", "情報提供のみで、投資助言ではありません。"),
    "repo": ("Write it like this: owner/repository", "Így írd be: tulajdonos/repó", "Schreib es so: besitzer/repository", "「所有者/リポジトリ」の形で入力してください"),
    "lang": ("Language", "Nyelv", "Sprache", "言語"), "license": ("License", "Licenc", "Lizenz", "ライセンス"), "issues": ("Open issues", "Nyitott hibák", "Offene Issues", "未解決のIssue"),
    "updated": ("Last push", "Utolsó feltöltés", "Letzter Push", "最終プッシュ"), "repos": ("Repositories", "Repók", "Repositories", "リポジトリ"), "followers": ("Followers", "Követők", "Follower", "フォロワー"),
    "joined": ("Joined", "Csatlakozott", "Beigetreten", "登録日"), "from": ("From", "Hely", "Ort", "場所"),
    "free": ("Free", "Ingyenes", "Kostenlos", "無料"), "price": ("Price", "Ár", "Preis", "価格"), "release": ("Release", "Megjelenés", "Erscheinung", "発売日"), "maker": ("Developer", "Fejlesztő", "Entwickler", "開発元"),
    "reviews": ("Reviews", "Értékelések", "Rezensionen", "レビュー"), "players": ("Playing now", "Most játszik", "Spielen gerade", "現在のプレイヤー"), "platforms": ("Platforms", "Platformok", "Plattformen", "対応OS"),
    "private": ("This profile is private.", "Ez a profil privát.", "Dieses Profil ist privat.", "このプロフィールは非公開です。"), "state": ("Status", "Állapot", "Status", "状態"), "most": ("Recently played", "Mostanában játszott", "Zuletzt gespielt", "最近のプレイ"),
    "map": ("Fortnite map", "Fortnite térkép", "Fortnite-Karte", "Fortniteマップ"), "shop": ("Fortnite shop", "Fortnite bolt", "Fortnite-Shop", "Fortniteショップ"), "more": ("and {n} more", "és még {n}", "und {n} weitere", "ほか{n}件"),
    "wins": ("Wins", "Győzelmek", "Siege", "勝利"), "matches": ("Matches", "Meccsek", "Matches", "試合"), "kills": ("Kills", "Kill", "Kills", "キル"), "kd": ("K/D", "K/D", "K/D", "K/D"), "winrate": ("Win rate", "Győzelmi arány", "Siegrate", "勝率"),
    "hours": ("Play time", "Játékidő", "Spielzeit", "プレイ時間"), "pass": ("Battle Pass level", "Battle Pass szint", "Battle-Pass-Stufe", "バトルパスレベル"),
    "level": ("Level", "Szint", "Level", "レベル"), "karma": ("Karma", "Karma", "Karma", "カルマ"), "points": ("Achievement points", "Achievement pontok", "Erfolgspunkte", "実績ポイント"), "rank": ("Rank", "Rang", "Rang", "ランク"),
    "first": ("First login", "Első belépés", "Erster Login", "初回ログイン"), "last": ("Last login", "Utolsó belépés", "Letzter Login", "最終ログイン"), "none": ("Never played on Hypixel.", "Még nem játszott a Hypixelen.", "Hat nie auf Hypixel gespielt.", "Hypixelで遊んだことがありません。"),
    "fmset": ("✅ Your Last.fm account is saved: **{name}**", "✅ A Last.fm fiókod elmentve: **{name}**", "✅ Dein Last.fm-Konto ist gespeichert: **{name}**", "✅ Last.fmアカウントを保存しました：**{name}**"),
    "fmgone": ("Your Last.fm account was removed.", "A Last.fm fiókod törölve.", "Dein Last.fm-Konto wurde entfernt.", "Last.fmアカウントを削除しました。"),
    "fmnone": ("No Last.fm account is saved. Use `/lastfm set`.", "Nincs mentett Last.fm fiók. Használd ezt: `/lastfm set`", "Kein Last.fm-Konto gespeichert. Nutze `/lastfm set`.", "Last.fmアカウントが保存されていません。`/lastfm set` を使ってください。"),
    "now": ("Now playing", "Most szól", "Läuft gerade", "再生中"), "before": ("Last played", "Utoljára szólt", "Zuletzt gehört", "最後に再生"), "recent": ("Recent songs", "Legutóbbi számok", "Letzte Songs", "最近の曲"),
    "topart": ("Top artists", "Kedvenc előadók", "Top-Künstler", "トップアーティスト"), "toptra": ("Top songs", "Kedvenc számok", "Top-Songs", "トップ曲"), "topalb": ("Top albums", "Kedvenc albumok", "Top-Alben", "トップアルバム"),
    "plays": ("{n} plays", "{n} lejátszás", "{n}-mal gehört", "{n}回再生"), "scrobbles": ("Songs played", "Lejátszott számok", "Gehörte Songs", "再生数"), "artists": ("Artists", "Előadók", "Künstler", "アーティスト"), "empty": ("Nothing here yet.", "Itt még nincs semmi.", "Hier ist noch nichts.", "まだ何もありません。"),
})


def number(value: float) -> str:
    """12 345.67 - more digits for small amounts."""
    digits = 0 if value == int(value) and abs(value) < 1e15 else 2 if abs(value) >= 1 else min(10, 3 - math.floor(math.log10(abs(value))))
    return f"{value:,.{digits}f}".replace(",", " ")


def day(value: Any) -> str:
    """A Discord date from an ISO text, seconds or milliseconds."""
    try:
        if isinstance(value, str):
            value = datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        return f"<t:{int(value / 1000 if value > 1e11 else value)}:D>"
    except (ValueError, TypeError, OverflowError):
        return "?"


async def rates(session: Any) -> dict[str, float]:
    """How much one unit is worth in euro."""
    data = await get_json(session, "https://api.frankfurter.dev/v1/latest", params={"base": "EUR"}, keep=3600)
    return {"EUR": 1.0, **{k: 1 / v for k, v in data["rates"].items() if v}}


async def coins(session: Any) -> dict[str, dict[str, float]]:
    """All coins in one request, reused for two minutes: the free limit is only a few requests per minute."""
    return await get_json(session, "https://api.coingecko.com/api/v3/simple/price", params={"ids": ",".join(COINS.values()), "vs_currencies": "eur,usd,huf", "include_24hr_change": "true"}, keep=120)


async def worth(session: Any, code: str) -> float | None:
    """One unit in euro, or None for an unknown code."""
    if code in COINS:
        return float((await coins(session))[COINS[code]]["eur"])
    return (await rates(session)).get(code)


def hypixel_level(exp: float) -> float:
    return max(1.0, math.sqrt(2 * exp + 30625) / 50 - 2.5)


class LookupCog(commands.Cog, name="Lekérések"):
    """Árfolyamok és nyilvános statisztikák."""

    currency = app_commands.Group(name="currency", description="Convert money and look up crypto prices.")
    github = app_commands.Group(name="github", description="Repositories and users on GitHub.")
    steam = app_commands.Group(name="steam", description="Games and users on Steam.")
    fortnite = app_commands.Group(name="fortnite", description="Map, shop and players of Fortnite.")
    lastfm = app_commands.Group(name="lastfm", description="What you listen to on Last.fm.")

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot

    async def start(self, interaction: discord.Interaction, key: str | None = None) -> str | None:
        """Language of the reply. ``key``: the API key this command needs; when it is empty the reply says so and None comes back."""
        lang = await self.bot.db.get_language(interaction.guild_id)
        if key == "":
            await interaction.response.send_message(web_problem(lang, "nokey"), ephemeral=True)
            return None
        await interaction.response.defer()
        return lang

    async def reply(self, interaction: discord.Interaction, embed: discord.Embed, link: tuple[str, str] | None = None) -> None:
        view = discord.ui.View()
        if link:
            view.add_item(discord.ui.Button(label=link[0], url=link[1]))
        with literal():
            await interaction.followup.send(embed=embed, **({"view": view} if link else {}))

    # ---------------------------------------------------------------- money
    @currency.command(name="convert", description="Convert money or crypto, for example 10 EUR to HUF.")
    @app_commands.describe(amount="How much?", source="From, for example EUR or BTC", target="To, for example HUF")
    async def convert(self, interaction: discord.Interaction, source: app_commands.Range[str, 2, 5], target: app_commands.Range[str, 2, 5], amount: app_commands.Range[float, 0.0, 1e12] = 1.0) -> None:
        a, b = source.strip().upper(), target.strip().upper()
        lang = await self.start(interaction)
        one = {c: await worth(self.bot.session, c) for c in (a, b)}
        unknown = next((c for c, v in one.items() if not v), None)
        if unknown:
            await interaction.followup.send(TEXT(lang, "code", c=esc(unknown)), ephemeral=True)
            return
        embed = create_embed(title=f"{number(amount)} {a} = {number(amount * one[a] / one[b])} {b}", description=TEXT(lang, "rate", a=a, b=b, n=number(one[a] / one[b])), color=0x2BA5B3)
        embed.set_footer(text=" · ".join((["CoinGecko"] if {a, b} & set(COINS) else []) + ([TEXT(lang, "ecb")] if {a, b} - set(COINS) - {"EUR"} else []) + [TEXT(lang, "notadvice")]))
        await self.reply(interaction, embed)

    @convert.autocomplete("source")
    @convert.autocomplete("target")
    async def currency_names(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        text = current.strip().upper()
        return [app_commands.Choice(name=c, value=c) for c in (*MONEY[:4], *list(COINS)[:6], *MONEY[4:], *list(COINS)[6:]) if text in c][:25]

    @currency.command(name="crypto", description="Prices of BTC, LTC, ETH and other coins.")
    @app_commands.describe(coin="One coin (empty = the ten best known)")
    async def crypto(self, interaction: discord.Interaction, coin: app_commands.Range[str, 2, 5] | None = None) -> None:
        lang = await self.start(interaction)
        code = (coin or "").strip().upper()
        if code and code not in COINS:
            await interaction.followup.send(TEXT(lang, "code", c=esc(code)), ephemeral=True)
            return
        data = await coins(self.bot.session)
        lines = []
        for c in [code] if code else list(COINS)[:10]:
            row = data.get(COINS[c]) or {}
            if not row:
                continue
            change = row.get("eur_24h_change") or 0
            lines.append(f"**{c}** · {number(row['eur'])} EUR · {number(row['usd'])} USD · {number(row['huf'])} HUF  {'📈' if change >= 0 else '📉'} {change:+.1f}%")
        embed = create_embed(title=TEXT(lang, "crypto"), description="\n".join(lines), color=0xF5B841)
        embed.set_footer(text=f"CoinGecko · 24h · {TEXT(lang, 'notadvice')}")
        await self.reply(interaction, embed)

    @crypto.autocomplete("coin")
    async def coin_names(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        return [app_commands.Choice(name=f"{c} ({name.replace('-', ' ')})", value=c) for c, name in COINS.items() if current.strip().upper() in c or current.strip().lower() in name][:25]

    # ---------------------------------------------------------------- GitHub
    async def hub(self, path: str) -> dict[str, Any]:
        return await get_json(self.bot.session, f"https://api.github.com/{path}", keep=300,
                              headers={"Accept": "application/vnd.github+json", **({"Authorization": f"Bearer {Config.GITHUB_TOKEN}"} if Config.GITHUB_TOKEN else {})})

    @github.command(name="repo", description="Stars, language and license of a repository.")
    @app_commands.describe(name="owner/repository or a link")
    async def repo(self, interaction: discord.Interaction, name: app_commands.Range[str, 3, 200]) -> None:
        lang = await self.start(interaction)
        found = re.fullmatch(r"(?:https?://)?(?:www\.)?(?:github\.com/)?([\w.\-]+)/([\w.\-]+?)(?:\.git)?/?(?:[?#].*|/.*)?", name.strip(), re.ASCII)
        if not found or set(found[1]) <= {"."} or set(found[2]) <= {"."}:
            await interaction.followup.send(TEXT(lang, "repo"), ephemeral=True)
            return
        r = await self.hub(f"repos/{found[1]}/{found[2]}")
        if r.get("private"):   # the owner's token may see more than the public does
            raise WebError("missing")
        embed = create_embed(title=r["full_name"], description=esc(r.get("description") or "")[:600] or None, color=0x6E7681)
        embed.set_thumbnail(url=r["owner"]["avatar_url"])
        for label, value in (("⭐", f"{r['stargazers_count']:,}"), ("🍴", f"{r['forks_count']:,}"), (TEXT(lang, "issues"), f"{r['open_issues_count']:,}"), (TEXT(lang, "lang"), r.get("language")),
                             (TEXT(lang, "license"), (r.get("license") or {}).get("spdx_id")), (TEXT(lang, "updated"), day(r.get("pushed_at")))):
            if value:
                embed.add_field(name=label, value=str(value))
        await self.reply(interaction, embed, ("GitHub", r["html_url"]))

    @github.command(name="user", description="A user or organisation on GitHub.")
    @app_commands.describe(name="GitHub name")
    async def hub_user(self, interaction: discord.Interaction, name: app_commands.Range[str, 1, 39]) -> None:
        lang = await self.start(interaction)
        if not re.fullmatch(r"[A-Za-z0-9\-]+", name.strip()):
            raise WebError("missing")
        u = await self.hub(f"users/{name.strip()}")
        embed = create_embed(title=u.get("name") or u["login"], description=esc(u.get("bio") or "")[:600] or None, color=0x6E7681)
        embed.set_thumbnail(url=u["avatar_url"])
        for label, value in ((TEXT(lang, "repos"), u.get("public_repos")), (TEXT(lang, "followers"), u.get("followers")), (TEXT(lang, "joined"), day(u.get("created_at")))):
            embed.add_field(name=label, value=str(value))
        await self.reply(interaction, embed, ("GitHub", u["html_url"]))

    # ---------------------------------------------------------------- Steam
    @steam.command(name="game", description="Price, reviews and players of a Steam game.")
    @app_commands.describe(name="Name of the game")
    async def steam_game(self, interaction: discord.Interaction, name: app_commands.Range[str, 1, 100]) -> None:
        lang = await self.start(interaction)
        country, words = {"hu": ("hu", "hungarian"), "de": ("de", "german"), "ja": ("jp", "japanese")}.get(lang, ("us", "english"))
        store = "https://store.steampowered.com"
        app = name.strip() if name.strip().isdigit() else None
        if app is None:
            rows = (await get_json(self.bot.session, f"{store}/api/storesearch/", params={"term": name.strip(), "cc": country, "l": "english"}, keep=600)).get("items") or []
            app = next((str(r["id"]) for r in rows if r.get("type") in (None, "app")), None)
        if app is None:
            raise WebError("missing")
        entry = (await get_json(self.bot.session, f"{store}/api/appdetails", params={"appids": app, "cc": country, "l": words}, keep=600) or {}).get(app) or {}
        if not entry.get("success"):
            raise WebError("missing")
        g = entry["data"]
        embed = create_embed(title=g["name"], description=html.unescape(re.sub(r"<[^>]+>", " ", g.get("short_description") or ""))[:700] or None, color=0x2A475E)
        embed.set_image(url=g.get("header_image"))
        price = g.get("price_overview")
        shown = TEXT(lang, "free") if g.get("is_free") else (f"~~{price['initial_formatted']}~~ **{price['final_formatted']}** (-{price['discount_percent']}%)" if price["discount_percent"] else price["final_formatted"]) if price else "-"
        try:
            total = (await get_json(self.bot.session, f"{store}/appreviews/{app}", params={"json": 1, "language": "all", "purchase_type": "all", "num_per_page": 0}, keep=600))["query_summary"]
            review = f"{total['total_positive'] * 100 // total['total_reviews']}% 👍 ({total['total_reviews']:,})" if total.get("total_reviews") else None
        except (WebError, KeyError):
            review = None
        try:
            online = (await get_json(self.bot.session, "https://api.steampowered.com/ISteamUserStats/GetNumberOfCurrentPlayers/v1/", params={"appid": app}, keep=120))["response"].get("player_count")
        except (WebError, KeyError):
            online = None
        for label, value in ((TEXT(lang, "price"), shown), (TEXT(lang, "reviews"), review), (TEXT(lang, "players"), f"{online:,}" if online is not None else None),
                             (TEXT(lang, "release"), (g.get("release_date") or {}).get("date")), (TEXT(lang, "maker"), ", ".join(g.get("developers") or [])[:200]),
                             (TEXT(lang, "platforms"), ", ".join(k.capitalize() for k, v in (g.get("platforms") or {}).items() if v))):
            if value:
                embed.add_field(name=label, value=value)
        view = discord.ui.View()
        view.add_item(discord.ui.Button(label="Steam", url=f"{store}/app/{app}/"))
        view.add_item(discord.ui.Button(label="SteamDB", url=f"https://steamdb.info/app/{app}/"))
        with literal():
            await interaction.followup.send(embed=embed, view=view)

    @steam.command(name="user", description="The public profile of a Steam user.")
    @app_commands.describe(name="Profile link, custom name or Steam ID")
    async def steam_user(self, interaction: discord.Interaction, name: app_commands.Range[str, 2, 150]) -> None:
        lang = await self.start(interaction)
        found = re.fullmatch(r"(?:https?://steamcommunity\.com/(?:id|profiles)/)?([\w\-]{2,64})/?", name.strip(), re.ASCII)
        if not found:
            raise WebError("missing")
        kind = "profiles" if re.fullmatch(r"7656\d{13}", found[1]) else "id"
        raw = await get_json(self.bot.session, f"https://steamcommunity.com/{kind}/{found[1]}/", params={"xml": 1}, keep=300, body=False)
        if b"<!ENTITY" in raw:
            raise WebError("down")
        try:
            root = ElementTree.fromstring(raw)
        except ElementTree.ParseError:
            raise WebError("missing") from None
        get = lambda key: html.unescape((root.findtext(key) or "").strip())  # noqa: E731
        if root.tag != "profile" or not get("steamID64"):
            raise WebError("missing")
        embed = create_embed(title=get("steamID") or found[1], color=0x2A475E)
        embed.set_thumbnail(url=get("avatarFull") or None)
        embed.add_field(name="Steam ID", value=f"`{get('steamID64')}`", inline=False)
        if get("privacyState") != "public":
            embed.description = TEXT(lang, "private")
        else:
            for label, value in ((TEXT(lang, "state"), re.sub(r"<[^>]+>", " ", get("stateMessage"))), (TEXT(lang, "joined"), get("memberSince")), (TEXT(lang, "from"), get("location"))):
                if value:
                    embed.add_field(name=label, value=esc(value)[:200])
            games = [f"{esc(html.unescape(g.findtext('gameName') or '?'))} · {g.findtext('hoursOnRecord') or '0'} h" for g in root.findall("mostPlayedGames/mostPlayedGame")]
            if games:
                embed.add_field(name=TEXT(lang, "most"), value="\n".join(games)[:1000], inline=False)
        view = discord.ui.View()
        view.add_item(discord.ui.Button(label="Steam", url=f"https://steamcommunity.com/profiles/{get('steamID64')}"))
        view.add_item(discord.ui.Button(label="SteamDB", url=f"https://steamdb.info/calculator/{get('steamID64')}/"))
        with literal():
            await interaction.followup.send(embed=embed, view=view)

    # ---------------------------------------------------------------- Fortnite
    @fortnite.command(name="map", description="The current Fortnite map.")
    async def fortnite_map(self, interaction: discord.Interaction) -> None:
        lang = await self.start(interaction)
        data = await get_json(self.bot.session, "https://fortnite-api.com/v1/map", keep=1800)
        embed = create_embed(title=TEXT(lang, "map"), color=0x7B4DFF)
        embed.set_image(url=data["data"]["images"]["pois"])
        await self.reply(interaction, embed)

    @fortnite.command(name="shop", description="What the Fortnite shop sells today.")
    async def fortnite_shop(self, interaction: discord.Interaction) -> None:
        lang = await self.start(interaction)
        data = (await get_json(self.bot.session, "https://fortnite-api.com/v2/shop", keep=1800))["data"]
        groups: dict[str, list[tuple[str, int]]] = {}
        for e in data.get("entries") or []:
            items = e.get("brItems") or []
            title = (e.get("bundle") or {}).get("name") or (items[0].get("name") if items else None)
            if title:   # jam tracks, cars and instruments are left out: there are hundreds
                row, place = (title, int(e.get("finalPrice") or 0)), groups.setdefault(((e.get("layout") or {}).get("name") or "Fortnite").strip(), [])
                if row not in place:
                    place.append(row)
        embed = create_embed(title=TEXT(lang, "shop"), description=day(data.get("date")), color=0x7B4DFF)
        size = 0
        for title, rows in list(groups.items())[:24]:
            lines = [f"{esc(n)} · **{p:,}**" for n, p in rows[:12]] + ([TEXT(lang, "more", n=len(rows) - 12)] if len(rows) > 12 else [])
            text = "\n".join(lines)[:1000]
            if size + len(text) + len(title) > 5200:
                break
            size += len(text) + len(title)
            embed.add_field(name=title[:250], value=text)
        embed.set_footer(text="V-Bucks · fortnite-api.com")
        await self.reply(interaction, embed)

    @fortnite.command(name="user", description="Statistics of a Fortnite player.")
    @app_commands.describe(name="Epic Games name", season="Only this season")
    async def fortnite_user(self, interaction: discord.Interaction, name: app_commands.Range[str, 2, 32], season: bool = False) -> None:
        lang = await self.start(interaction, Config.FORTNITE_API_KEY)
        if lang is None:
            return
        try:
            data = (await get_json(self.bot.session, "https://fortnite-api.com/v2/stats/br/v2", params={"name": name, "timeWindow": "season" if season else "lifetime"}, headers={"Authorization": Config.FORTNITE_API_KEY}, keep=300))["data"]
        except WebError as exc:
            if exc.kind == "key":   # 403 also means: this player hides the statistics
                await interaction.followup.send(TEXT(lang, "private"), ephemeral=True)
                return
            raise
        s = ((data.get("stats") or {}).get("all") or {}).get("overall") or {}
        embed = create_embed(title=data["account"]["name"], color=0x7B4DFF)
        for label, value in ((TEXT(lang, "wins"), s.get("wins")), (TEXT(lang, "matches"), s.get("matches")), (TEXT(lang, "winrate"), f"{s.get('winRate', 0)}%"), (TEXT(lang, "kills"), s.get("kills")), (TEXT(lang, "kd"), s.get("kd")),
                             (TEXT(lang, "hours"), f"{(s.get('minutesPlayed') or 0) // 60:,} h"), (TEXT(lang, "pass"), (data.get("battlePass") or {}).get("level"))):
            if value is not None:
                embed.add_field(name=label, value=f"{value:,}" if isinstance(value, int) else str(value))
        await self.reply(interaction, embed)

    # ---------------------------------------------------------------- Hypixel
    @app_commands.command(name="hypixel", description="Level and game statistics of a Hypixel player.")
    @app_commands.describe(name="Minecraft name")
    async def hypixel_user(self, interaction: discord.Interaction, name: app_commands.Range[str, 3, 16]) -> None:
        lang = await self.start(interaction, Config.HYPIXEL_API_KEY)
        if lang is None:
            return
        if not re.fullmatch(r"\w+", name, re.ASCII):
            raise WebError("missing")
        who = await profile(self.bot.session, name)
        p = (await get_json(self.bot.session, "https://api.hypixel.net/v2/player", params={"uuid": who["id"]}, headers={"API-Key": Config.HYPIXEL_API_KEY}, keep=300)).get("player")
        if not p:
            await interaction.followup.send(TEXT(lang, "none"), ephemeral=True)
            return
        rank = p.get("rank") if p.get("rank") not in (None, "NORMAL") else "MVP++" if p.get("monthlyPackageRank") == "SUPERSTAR" else (p.get("newPackageRank") or "").replace("_PLUS", "+") or "-"
        embed = create_embed(title=who["name"], color=0xFFAA00)
        embed.set_thumbnail(url=f"https://mc-heads.net/avatar/{who['id']}/128")
        for label, value in ((TEXT(lang, "level"), f"{hypixel_level(p.get('networkExp') or 0):.1f}"), (TEXT(lang, "rank"), rank), (TEXT(lang, "karma"), f"{p.get('karma') or 0:,}"), (TEXT(lang, "points"), f"{p.get('achievementPoints') or 0:,}"),
                             (TEXT(lang, "first"), day(p.get("firstLogin"))), (TEXT(lang, "last"), day(p.get("lastLogin")))):
            embed.add_field(name=label, value=value)
        stats = p.get("stats") or {}
        for title, key, wins, kills, deaths in (("Bed Wars", "Bedwars", "wins_bedwars", "final_kills_bedwars", "final_deaths_bedwars"), ("SkyWars", "SkyWars", "wins", "kills", "deaths"), ("Duels", "Duels", "wins", "kills", "deaths")):
            s = stats.get(key) or {}
            if s:
                embed.add_field(name=title, value=f"{TEXT(lang, 'wins')}: **{s.get(wins) or 0:,}**\n{TEXT(lang, 'kills')}: **{s.get(kills) or 0:,}**\nK/D: **{(s.get(kills) or 0) / max(1, s.get(deaths) or 0):.2f}**")
        await self.reply(interaction, embed)

    # ---------------------------------------------------------------- Last.fm
    async def fm(self, method: str, user: str, **params: Any) -> dict[str, Any]:
        data = await get_json(self.bot.session, "https://ws.audioscrobbler.com/2.0/", params={"method": method, "user": user, "api_key": Config.LASTFM_API_KEY, "format": "json", **params}, keep=30)
        if data.get("error"):
            raise WebError({6: "missing", 10: "key", 26: "key", 29: "limit", 17: "missing"}.get(data["error"], "down"))
        return data

    async def fm_name(self, interaction: discord.Interaction, member: discord.abc.User | None) -> tuple[str, str] | None:
        lang = await self.start(interaction, Config.LASTFM_API_KEY)
        if lang is None:
            return None
        name = await self.bot.db.get_lastfm((member or interaction.user).id)
        if not name:
            await interaction.followup.send(TEXT(lang, "fmnone"), ephemeral=True)
            return None
        return lang, name

    @staticmethod
    def art(row: dict[str, Any]) -> str | None:
        return next((i["#text"] for i in reversed(row.get("image") or []) if i.get("#text")), None)

    @lastfm.command(name="set", description="Save your Last.fm name.")
    @app_commands.describe(name="Your Last.fm name")
    async def fm_set(self, interaction: discord.Interaction, name: app_commands.Range[str, 2, 40]) -> None:
        lang = await self.start(interaction, Config.LASTFM_API_KEY)
        if lang is None:
            return
        real = (await self.fm("user.getinfo", name.strip()))["user"]["name"]
        await self.bot.db.set_lastfm(interaction.user.id, real)
        await interaction.followup.send(TEXT(lang, "fmset", name=esc(real)))

    @lastfm.command(name="remove", description="Delete your saved Last.fm name.")
    async def fm_remove(self, interaction: discord.Interaction) -> None:
        await self.bot.db.set_lastfm(interaction.user.id, None)
        await interaction.response.send_message(TEXT(await self.bot.db.get_language(interaction.guild_id), "fmgone"), ephemeral=True)

    @lastfm.command(name="now", description="What somebody is listening to right now.")
    @app_commands.describe(member="Empty = you")
    async def fm_now(self, interaction: discord.Interaction, member: discord.User | None = None) -> None:
        found = await self.fm_name(interaction, member)
        if not found:
            return
        lang, name = found
        rows = (await self.fm("user.getrecenttracks", name, limit=1))["recenttracks"].get("track") or []
        rows = rows if isinstance(rows, list) else [rows]
        if not rows:
            await interaction.followup.send(TEXT(lang, "empty"), ephemeral=True)
            return
        t = rows[0]
        playing = (t.get("@attr") or {}).get("nowplaying") == "true"
        embed = create_embed(title=t["name"][:250], description=f"**{esc(t['artist'].get('#text') or t['artist'].get('name') or '')}**\n{esc((t.get('album') or {}).get('#text') or '')}", color=0xD51007)
        embed.set_author(name=f"{name} · {TEXT(lang, 'now' if playing else 'before')}")
        embed.set_thumbnail(url=self.art(t))
        await self.reply(interaction, embed, ("Last.fm", t["url"]) if str(t.get("url", "")).startswith("https://") else None)

    @lastfm.command(name="recent", description="The last ten songs.")
    @app_commands.describe(member="Empty = you")
    async def fm_recent(self, interaction: discord.Interaction, member: discord.User | None = None) -> None:
        found = await self.fm_name(interaction, member)
        if not found:
            return
        lang, name = found
        rows = (await self.fm("user.getrecenttracks", name, limit=10))["recenttracks"].get("track") or []
        lines = [f"{'▶️' if not t.get('date') else '<t:' + str(t['date']['uts']) + ':R>'} **{esc(t['name'])}** · {esc(t['artist'].get('#text') or '')}" for t in (rows if isinstance(rows, list) else [rows])[:10]]
        embed = create_embed(title=TEXT(lang, "recent"), description="\n".join(lines)[:4000] or TEXT(lang, "empty"), color=0xD51007)
        embed.set_author(name=name)
        await self.reply(interaction, embed)

    @lastfm.command(name="top", description="Top artists, songs or albums.")
    @app_commands.describe(kind="What?", period="How long?", member="Empty = you")
    @app_commands.choices(kind=[app_commands.Choice(name=n, value=v) for v, n in (("artists", "Artists"), ("tracks", "Songs"), ("albums", "Albums"))],
                          period=[app_commands.Choice(name=n, value=v) for v, n in (("7day", "7 days"), ("1month", "1 month"), ("3month", "3 months"), ("6month", "6 months"), ("12month", "1 year"), ("overall", "All time"))])
    async def fm_top(self, interaction: discord.Interaction, kind: app_commands.Choice[str], period: app_commands.Choice[str] | None = None, member: discord.User | None = None) -> None:
        found = await self.fm_name(interaction, member)
        if not found:
            return
        lang, name = found
        data = await self.fm(f"user.gettop{kind.value}", name, period=period.value if period else "7day", limit=10)
        rows = data[f"top{kind.value}"].get(kind.value[:-1]) or []
        lines = [f"**{i}.** {esc(r['name'])}{' · ' + esc(r['artist']['name']) if kind.value != 'artists' else ''} - {TEXT(lang, 'plays', n=r['playcount'])}" for i, r in enumerate(rows if isinstance(rows, list) else [rows], 1)]
        embed = create_embed(title=TEXT(lang, {"artists": "topart", "tracks": "toptra", "albums": "topalb"}[kind.value]), description="\n".join(lines)[:4000] or TEXT(lang, "empty"), color=0xD51007)
        embed.set_author(name=name)
        await self.reply(interaction, embed)

    @lastfm.command(name="profile", description="Statistics of a Last.fm account.")
    @app_commands.describe(member="Empty = you")
    async def fm_profile(self, interaction: discord.Interaction, member: discord.User | None = None) -> None:
        found = await self.fm_name(interaction, member)
        if not found:
            return
        lang, name = found
        u = (await self.fm("user.getinfo", name))["user"]
        embed = create_embed(title=u["name"], color=0xD51007)
        embed.set_thumbnail(url=self.art(u))
        for label, value in ((TEXT(lang, "scrobbles"), u.get("playcount")), (TEXT(lang, "artists"), u.get("artist_count")), (TEXT(lang, "joined"), day(int((u.get("registered") or {}).get("unixtime") or 0)))):
            if value:
                embed.add_field(name=label, value=f"{int(value):,}" if str(value).isdigit() else str(value))
        await self.reply(interaction, embed, ("Last.fm", u["url"]))


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(LookupCog(bot))
