"""/minecraft - achievements with your own text, servers, skins and public account data."""
from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import random
import re
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from bot.core.bot import CommunityBot
from bot.core.reply_language import literal
from bot.core.texts import speaker, web_problem
from bot.core.utils import create_embed
from bot.services import cards, mc_status
from bot.services.webdata import WebError, get_json
from config import Config

logger = logging.getLogger("bot.minecraft")
GREEN = 0x5FA83B
# Well-known public servers. MINECRAFT_SERVERS in the .env adds more.
SERVERS = ("mc.hypixel.net", "play.cubecraft.net", "mc.gommehd.net", "play.wynncraft.com", "play.mccisland.net", "play.manacube.com", "play.originrealms.com", "purpleprison.net",
           "play.earthmc.net", "hub.mc-complex.com", "play.pvplegacy.net", "play.jartexnetwork.com", "minehut.com", "play.vulengate.com", "2b2t.org", "donutsmp.net", "play.minesuperior.com",
           "opblocks.com", "play.extremecraft.net", "hub.opblocks.com")
TITLES = {"en": ("Advancement made!", "Achievement get!", "Goal reached!", "Challenge complete!"), "hu": ("Előrelépés elérve!", "Teljesítmény elérve!", "Cél elérve!", "Kihívás teljesítve!"),
          "de": ("Fortschritt erzielt!", "Erfolg erzielt!", "Ziel erreicht!", "Aufgabe abgeschlossen!"), "ja": ("進捗を達成しました！", "実績を解除しました！", "目標を達成しました！", "挑戦を完了しました！")}
TEXT = speaker({
    "name": ("A Minecraft name has 3 to 16 letters, numbers or underscores.", "Egy Minecraft név 3-16 betű, szám vagy aláhúzás.", "Ein Minecraft-Name hat 3 bis 16 Buchstaben, Zahlen oder Unterstriche.", "Minecraftの名前は英数字とアンダースコアで3〜16文字です。"),
    "address": ("This isn't a server address.", "Ez nem szervercím.", "Das ist keine Serveradresse.", "サーバーアドレスではありません。"),
    "offline": ("🔴 **{ip}** is offline.", "🔴 **{ip}** most nem elérhető.", "🔴 **{ip}** ist offline.", "🔴 **{ip}** はオフラインです。"),
    "address_l": ("Address", "Cím", "Adresse", "アドレス"), "players": ("Players", "Játékosok", "Spieler", "プレイヤー"), "version": ("Version", "Verzió", "Version", "バージョン"),
    "skin": ("Skin of {name}", "{name} skinje", "Skin von {name}", "{name} のスキン"), "download": ("Download skin", "Skin letöltése", "Skin herunterladen", "スキンをダウンロード"),
    "model": ("Model", "Modell", "Modell", "モデル"), "slim": ("Slim arms", "Vékony kar", "Schmale Arme", "細い腕"), "wide": ("Normal arms", "Normál kar", "Normale Arme", "通常の腕"),
    "cape": ("Cape", "Köpeny", "Umhang", "マント"), "yes": ("Yes", "Van", "Ja", "あり"), "no": ("No", "Nincs", "Nein", "なし"),
    "public": ("Only public data of the account.", "Csak a fiók nyilvános adatai.", "Nur öffentliche Daten des Kontos.", "アカウントの公開データのみです。"),
    "again": ("Another one", "Másik szerver", "Noch einer", "別のサーバー"),
})


async def profile(session: Any, name: str) -> dict[str, Any]:
    """Public account data: id, name, skin, cape. WebError when there is no such name."""
    found = await get_json(session, f"https://api.mojang.com/users/profiles/minecraft/{name}", keep=600)
    data = await get_json(session, f"https://sessionserver.mojang.com/session/minecraft/profile/{found['id']}", keep=600)
    textures: dict[str, Any] = {}
    for prop in data.get("properties") or []:
        if prop.get("name") == "textures":
            textures = json.loads(base64.b64decode(prop["value"])).get("textures") or {}
    skin = textures.get("SKIN") or {}
    raw = found["id"]
    return {"id": raw, "uuid": f"{raw[:8]}-{raw[8:12]}-{raw[12:16]}-{raw[16:20]}-{raw[20:]}", "name": data.get("name") or found["name"],
            "skin": (skin.get("url") or "").replace("http://", "https://") or None, "slim": (skin.get("metadata") or {}).get("model") == "slim", "cape": bool(textures.get("CAPE"))}


STATUS = speaker({
    "manage": ("You need the Manage Server permission.", "Ehhez Szerver kezelése jogosultság kell.", "Dafür brauchst du das Recht „Server verwalten“.", "「サーバー管理」権限が必要です。"),
    "address": ("That isn't a server address. For example: play.example.com", "Ez nem szervercím. Például: play.example.com", "Das ist keine Serveradresse. Zum Beispiel: play.example.com", "サーバーアドレスではありません。例: play.example.com"),
    "channel": ("Choose a channel where I may send messages and embeds.", "Válassz egy csatornát, ahova üzenetet és beágyazást küldhetek.", "Wähle einen Kanal, in den ich Nachrichten und Einbettungen senden darf.", "メッセージと埋め込みを送信できるチャンネルを選んでください。"),
    "on": ("✅ The state of the server is in {channel}. It updates every 5 minutes.", "✅ A szerver állapota itt látható: {channel}. 5 percenként frissül.", "✅ Der Zustand des Servers steht in {channel}. Er aktualisiert sich alle 5 Minuten.", "✅ サーバーの状態を {channel} に表示します。5分ごとに更新されます。"),
    "off": ("The status message is off.", "Az állapot üzenet kikapcsolva.", "Die Statusnachricht ist aus.", "ステータスメッセージをオフにしました。"),
})


class Another(discord.ui.View):
    def __init__(self, cog: "MinecraftCog", lang: str) -> None:
        super().__init__(timeout=180)
        button = discord.ui.Button(label=TEXT(lang, "again"), emoji="🎲", style=discord.ButtonStyle.primary)

        async def callback(interaction: discord.Interaction) -> None:
            await interaction.response.defer()
            embed, icon = await cog.random(lang)
            with literal():
                await interaction.edit_original_response(embed=embed, attachments=[icon] if icon else [], view=self)
        button.callback = callback
        self.add_item(button)


class MinecraftCog(commands.Cog, name="Minecraft"):
    """Minecraft kép, szerver és skin parancsok."""

    minecraft = app_commands.Group(name="minecraft", description="Achievements, servers, skins and players.")

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        self.refresh.start()

    async def cog_unload(self) -> None:
        self.refresh.cancel()

    @tasks.loop(minutes=5)
    async def refresh(self) -> None:
        if self.bot.features.on("minecraft"):
            await mc_status.update_all(self.bot)

    @refresh.before_loop
    async def _ready(self) -> None:
        try:
            await self.bot.wait_until_ready()
        except RuntimeError:
            pass

    async def lang(self, interaction: discord.Interaction) -> str:
        return await self.bot.db.get_language(interaction.guild_id)

    async def status(self, ip: str, lang: str) -> tuple[discord.Embed, discord.File | None, bool]:
        data = await get_json(self.bot.session, f"https://api.mcsrvstat.us/3/{ip}", keep=240)
        if not data.get("online"):
            return create_embed(description=TEXT(lang, "offline", ip=ip), color=0xD9534F), None, False
        motd = "\n".join(line.strip() for line in (data.get("motd") or {}).get("clean") or [])
        players = data.get("players") or {}
        embed = create_embed(title=ip, description=discord.utils.escape_markdown(motd)[:500] or None, color=GREEN)
        embed.add_field(name=TEXT(lang, "address_l"), value=f"`{ip}`")
        embed.add_field(name=TEXT(lang, "players"), value=f"{players.get('online', 0):,} / {players.get('max', 0):,}".replace(",", " "))
        embed.add_field(name=TEXT(lang, "version"), value=str(data.get("version") or "?")[:100])
        icon = None
        if str(data.get("icon", "")).startswith("data:image/png;base64,"):
            try:
                icon = discord.File(io.BytesIO(base64.b64decode(data["icon"].split(",", 1)[1])), "icon.png")
                embed.set_thumbnail(url="attachment://icon.png")
            except ValueError:
                pass
        return embed, icon, True

    async def random(self, lang: str) -> tuple[discord.Embed, discord.File | None]:
        last: tuple[discord.Embed, discord.File | None] = (create_embed(description=web_problem(lang, "down")), None)
        for ip in random.sample(list(dict.fromkeys((*SERVERS, *Config.MINECRAFT_SERVERS))), 5):
            try:
                embed, icon, online = await self.status(ip, lang)
            except WebError:
                continue
            if online:
                return embed, icon
        return last

    @minecraft.command(name="achievement", description="An achievement picture with your own text.")
    @app_commands.describe(text="What was achieved?", title="Text above it (empty = in the server's language)", icon="Picture (empty = random)")
    @app_commands.choices(icon=[app_commands.Choice(name=n, value=v) for v, n in (("sword", "Sword"), ("gem", "Gem"), ("cake", "Cake"), ("heart", "Heart"), ("block", "Grass block"), ("star", "Star"), ("potion", "Potion"), ("pick", "Pickaxe"))])
    async def achievement(self, interaction: discord.Interaction, text: app_commands.Range[str, 1, 90], title: app_commands.Range[str, 1, 40] | None = None, icon: app_commands.Choice[str] | None = None) -> None:
        lang = await self.lang(interaction)
        head = title or random.choice(TITLES.get(lang, TITLES["en"]))
        data = await asyncio.to_thread(cards.achievement, head, cards.plain(text, interaction.guild), icon.value if icon else None)
        await interaction.response.send_message(file=discord.File(io.BytesIO(data), "achievement.png"))

    @minecraft.command(name="randomserver", description="A random Minecraft server that is online now.")
    async def randomserver(self, interaction: discord.Interaction) -> None:
        lang = await self.lang(interaction)
        await interaction.response.defer()
        embed, icon = await self.random(lang)
        with literal():
            await interaction.followup.send(embed=embed, view=Another(self, lang), **({"file": icon} if icon else {}))

    @minecraft.command(name="status", description="A message that always shows the state of your server (Manage Server).")
    @app_commands.describe(address="For example play.example.com. Empty = switch it off", channel="Where should the message be?")
    async def status_message(self, interaction: discord.Interaction, address: app_commands.Range[str, 4, 100] | None = None, channel: discord.TextChannel | None = None) -> None:
        lang = await self.lang(interaction)
        if not interaction.guild or not interaction.permissions.manage_guild:
            await interaction.response.send_message("❌ " + STATUS(lang, "manage"), ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        place = channel or interaction.channel
        with literal():
            try:
                await mc_status.save(self.bot, interaction.guild, address or "", str(place.id))
            except mc_status.StatusError as exc:
                key = next(k for k, text in mc_status.PROBLEMS.items() if text == str(exc))
                await interaction.followup.send("❌ " + STATUS(lang, key), ephemeral=True)
                return
            await interaction.followup.send(STATUS(lang, "on", channel=place.mention) if address else STATUS(lang, "off"), ephemeral=True)

    @minecraft.command(name="server", description="Players, version and description of a server.")
    @app_commands.describe(address="For example mc.hypixel.net")
    async def server(self, interaction: discord.Interaction, address: app_commands.Range[str, 4, 100]) -> None:
        lang = await self.lang(interaction)
        ip = address.strip().lower()
        if not re.fullmatch(r"(?=.{4,100}$)[a-z0-9](?:[a-z0-9.\-]*[a-z0-9])?\.[a-z0-9\-]+(?::\d{1,5})?", ip):
            await interaction.response.send_message(TEXT(lang, "address"), ephemeral=True)
            return
        await interaction.response.defer()
        try:
            embed, icon, _ = await self.status(ip, lang)
        except WebError as exc:
            await interaction.followup.send(web_problem(lang, exc.kind), ephemeral=True)
            return
        with literal():
            await interaction.followup.send(embed=embed, **({"file": icon} if icon else {}))

    async def player(self, interaction: discord.Interaction, name: str) -> tuple[str, dict[str, Any]] | None:
        lang = await self.lang(interaction)
        if not re.fullmatch(r"\w{3,16}", name.strip(), re.ASCII):
            await interaction.response.send_message(TEXT(lang, "name"), ephemeral=True)
            return None
        await interaction.response.defer()
        try:
            return lang, await profile(self.bot.session, name.strip())
        except (WebError, KeyError, ValueError, TypeError) as exc:
            await interaction.followup.send(web_problem(lang, getattr(exc, "kind", "down")), ephemeral=True)
            return None

    @minecraft.command(name="skin", description="The skin of a Minecraft player.")
    @app_commands.describe(name="Minecraft name")
    async def skin(self, interaction: discord.Interaction, name: str) -> None:
        found = await self.player(interaction, name)
        if not found:
            return
        lang, p = found
        embed = create_embed(title=TEXT(lang, "skin", name=p["name"]), color=GREEN)
        embed.set_image(url=f"https://mc-heads.net/body/{p['id']}/400")
        embed.set_footer(text="mc-heads.net")
        view = discord.ui.View()
        if p["skin"]:
            view.add_item(discord.ui.Button(label=TEXT(lang, "download"), url=p["skin"]))
        with literal():
            await interaction.followup.send(embed=embed, view=view)

    @minecraft.command(name="user", description="The public data of a Minecraft account.")
    @app_commands.describe(name="Minecraft name")
    async def user(self, interaction: discord.Interaction, name: str) -> None:
        found = await self.player(interaction, name)
        if not found:
            return
        lang, p = found
        embed = create_embed(title=p["name"], color=GREEN)
        embed.add_field(name="UUID", value=f"`{p['uuid']}`", inline=False)
        embed.add_field(name=TEXT(lang, "model"), value=TEXT(lang, "slim" if p["slim"] else "wide"))
        embed.add_field(name=TEXT(lang, "cape"), value=TEXT(lang, "yes" if p["cape"] else "no"))
        embed.set_thumbnail(url=f"https://mc-heads.net/avatar/{p['id']}/128")
        embed.set_footer(text=TEXT(lang, "public"))
        with literal():
            await interaction.followup.send(embed=embed)


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(MinecraftCog(bot))
