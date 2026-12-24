"""One list of everything that can be switched off or put into maintenance, and the state of it.

* The bot owner switches a feature off for everybody it disappears from the
  documentation and /help, its commands and buttons answer that it is disabled, and it stops working in the background.
* Maintenance looks like "off" for commands and background work, but stays visible with the reason. The bot owner can
  still use the feature, to try the fix.
* Maintenance of the whole bot or of single shards stops commands and buttons there. Automatic protection (AutoMod,
  logs, welcome messages…) keeps running, because a server must not be unprotected during an update.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any

import discord

from config import Config

logger = logging.getLogger("bot.features")


@dataclass(frozen=True)
class Feature:
    names: tuple[str, str, str, str]        # en, hu, de, ja; the Hungarian one is the website's translation key
    icon: str
    cogs: tuple[str, ...]
    pages: tuple[str, ...] = ()
    docs: tuple[str, ...] = ()              # documentation pages
    buttons: tuple[str, ...] = ()           # beginnings of custom_id
    api: tuple[str, ...] = ()               # extra /api/guild/<id>/<section> names besides the pages


FEATURES: dict[str, Feature] = {
    "moderation": Feature(("Moderation commands", "Moderációs parancsok", "Moderationsbefehle", "モデレーションコマンド"), "🔨", ("Moderáció", "Moderációs eszközök")),
    "automod": Feature(("AutoMod and Anti-Raid", "AutoMod és Anti-Raid", "AutoMod und Anti-Raid", "AutoMod と Anti-Raid"), "🛡️", ("AutoMod",), ("automod", "antiraid")),
    "honeypot": Feature(("Honeypot", "Honeypot", "Honeypot", "ハニーポット"), "🪤", ("Csapda csatorna",), ("honeypot",)),
    "logs": Feature(("Server logs", "Szerver napló", "Server-Protokoll", "サーバーログ"), "📋", ("Szerver Logok",), ("logs",)),
    "permissions": Feature(("Fake permissions", "Botos jogok", "Bot-Rechte", "ボット専用の権限"), "🔑", ("Fake Permissions",), ("permissions",), ("fake-permissions",)),
    "backups": Feature(("Server backups", "Szerver mentések", "Server-Backups", "サーバーのバックアップ"), "🗄️", ("Backups",), ("backups",), ("backups",)),
    "welcome": Feature(("Welcome and auto-role", "Üdvözlés és auto-rang", "Begrüßung und Auto-Rolle", "ウェルカムと自動ロール"), "👋", ("Üdvözlés",), ("welcome",), ("welcome",)),
    "verification": Feature(("Verification", "Verifikáció", "Verifizierung", "認証"), "🪪", ("Verifikáció",), ("verification",), ("verification",), ("vantiq:verify",)),
    "roles": Feature(("Role commands", "Rang parancsok", "Rollenbefehle", "ロールコマンド"), "🏷️", ("Rangok",)),
    "rolepanels": Feature(("Role panels", "Rangválasztó panelek", "Rollen-Panels", "ロールパネル"), "🏷️", ("Szerepkör Panelek",), ("rolepanels",), (), ("role_toggle:", "vantiq:rolepanel:")),
    "tempvoice": Feature(("Voicemaster", "Voicemaster", "Voicemaster", "Voicemaster"), "🎙️", ("Temp Voice",), ("tempvoice",)),
    "levels": Feature(("Levels", "Szintek", "Level", "レベル"), "🏆", ("Szintrendszer",), ("levels", "rewards")),
    "economy": Feature(("Economy and shop", "Gazdaság és bolt", "Wirtschaft und Shop", "経済とショップ"), "🪙", ("Gazdaság", "Bank"), ("economy", "shop")),
    "arcade": Feature(("Coin games", "Érme játékok", "Münzspiele", "コインゲーム"), "🕹️", ("Minijátékok",)),
    "explore": Feature(("Forest and zoo", "Erdő és állatkert", "Wald und Zoo", "森と動物園"), "🌿", ("Állatkert",)),
    "games": Feature(("Games", "Játékok", "Spiele", "ゲーム"), "🎮", ("Játékok",), (), ("games",)),
    "channelgames": Feature(("Counting and word chain", "Számolás és szólánc", "Zählen und Wortkette", "カウントとしりとり"), "🔢", ("Csatorna játékok",), ("counting", "wordchain")),
    "tickets": Feature(("Tickets", "Ticketek", "Tickets", "チケット"), "🎫", ("Tickets",), ("tickets",), ("tickets",), ("ticket:", "vantiq:trate:"), ("ticketpanels", "ticketplus")),
    "social": Feature(("Social alerts", "Közösségi értesítők", "Social-Benachrichtigungen", "ソーシャル通知"), "📣", ("Stream értesítők",), ("streams",), ("social",)),
    "gamenews": Feature(("Game notifications", "Játék értesítők", "Spiele-Benachrichtigungen", "ゲーム通知"), "🕹️", ("Game Notifications",), ("gamenews",)),
    "news": Feature(("News", "Hírek", "Nachrichten", "ニュース"), "📰", ("Hírek",), ("news",), ("news",)),
    "bumps": Feature(("Automatic Bump", "Automata Bump", "Automatischer Bump", "自動バンプ"), "🚀", ("Automatic Bump",), ("bumps",)),
    "birthdays": Feature(("Birthdays", "Születésnapok", "Geburtstage", "誕生日"), "🎂", ("Születésnapok",), ("birthdays",)),
    "music": Feature(("Music", "Zene", "Musik", "音楽"), "🎵", ("Zene",), ("music",), ("music",), ("music:",)),
    "embeds": Feature(("Message builder", "Üzenetkészítő", "Nachrichten-Editor", "メッセージ作成"), "🧩", ("Embed",), (), ("builder",), (), ("embeds",)),
    "counters": Feature(("Statistics channels", "Statisztika csatornák", "Statistikkanäle", "統計チャンネル"), "📊", ("Statisztika csatornák",), ("counters",)),
    "stats": Feature(("Activity statistics", "Aktivitási statisztika", "Aktivitätsstatistik", "アクティビティ統計"), "📈", ("Statisztika",)),
    "starboard": Feature(("Starboard", "Starboard", "Starboard", "スターボード"), "⭐", ("Starboard",), ("starboard",)),
    "giveaways": Feature(("Giveaways", "Nyereményjátékok", "Verlosungen", "プレゼント企画"), "🎉", ("Nyereményjátékok",), ("giveaways",), ("giveaways",), ("giveaway:",)),
    "question": Feature(("Question of the day", "Napi kérdés", "Frage des Tages", "今日の質問"), "❓", ("Napi kérdés",), ("question",), ("question",), ("vantiq:dq:",), ("questions",)),
    "namedays": Feature(("Name days", "Névnapok", "Namenstage", "聖名祝日"), "🌼", ("Névnapok",), ("namedays",), ("namedays",)),
    "invites": Feature(("Invite logger", "Meghívó napló", "Einladungsprotokoll", "招待ログ"), "📨", ("Meghívók",), ("invites",), ("invites",), (), ("invitestats",)),
    "fun": Feature(("Fun commands", "Szórakozás", "Spaßbefehle", "お楽しみコマンド"), "🎈", ("Fun",), (), ("fun",)),
    "minecraft": Feature(("Minecraft", "Minecraft", "Minecraft", "Minecraft"), "⛏️", ("Minecraft",), (), ("minecraft",)),
    "lookup": Feature(("Game and web lookups", "Lekérések", "Abfragen", "検索と統計"), "🔎", ("Lekérések",), (), ("lookup",)),
    "customcommands": Feature(("Custom commands", "Saját parancsok", "Eigene Befehle", "カスタムコマンド"), "⌨️", ("Saját parancsok",), ("customcommands",), ("customcommands",)),
    "define": Feature(("Dictionary", "Szótár", "Wörterbuch", "辞書"), "📖", ("Szótár",)),
    "websites": Feature(("Downloads and website tools", "Letöltés és weboldal eszközök", "Downloads und Webseiten-Tools", "ダウンロードとウェブツール"), "🌐", ("Weboldalak",), (), ("downloads",)),
    "audio": Feature(("Audio effects", "Hangeffektek", "Audioeffekte", "オーディオエフェクト"), "🎚️", ("Hangeffektek",)),
    "texttools": Feature(("Text tools and text to speech", "Szövegeszközök és felolvasás", "Textwerkzeuge und Vorlesen", "テキストツールと読み上げ"), "🔤", ("Szöveg eszközök",), (), ("texttools",)),
    "polls": Feature(("Polls", "Szavazás", "Umfragen", "投票"), "🗳️", ("Szavazás",), (), (), ("poll_opt:",)),
    "suggestions": Feature(("Suggestions", "Javaslatok", "Vorschläge", "提案"), "💡", ("Javaslatok",), (), (), ("suggestion:",)),
    "reminders": Feature(("Reminders", "Emlékeztetők", "Erinnerungen", "リマインダー"), "⏰", ("Emlékeztetők",)),
    "images": Feature(("Images and GIFs", "Képek és GIF-ek", "Bilder und GIFs", "画像と GIF"), "🖼️", ("Képkereső", "Képszerkesztés")),
}
PAGE_FEATURE = {page: key for key, f in FEATURES.items() for page in (*f.pages, *f.api)}
COG_FEATURE = {cog: key for key, f in FEATURES.items() for cog in f.cogs}
LANGS = {"en": 0, "hu": 1, "de": 2, "ja": 3}
# Pages that hold several features: hidden only when all of them are off.
SHARED_PAGES = {"alerts": ("social", "gamenews", "news")}
WEBSITE = "website"   # not a feature: the whole bot can be in maintenance

DISABLED = {"en": "🚫 **{name}** is disabled at the moment.", "hu": "🚫 A(z) **{name}** funkció jelenleg ki van kapcsolva.",
            "de": "🚫 **{name}** ist im Moment deaktiviert.", "ja": "🚫 **{name}** は現在無効になっています。"}
MAINTENANCE = {"en": "🛠️ **{name}** is under maintenance right now. Please try again later.", "hu": "🛠️ **{name}**: most karbantartás alatt van. Próbáld újra később.",
               "de": "🛠️ **{name}** wird gerade gewartet. Bitte versuche es später noch einmal.", "ja": "🛠️ **{name}** は現在メンテナンス中です。あとでもう一度お試しください。"}
REASON = {"en": "Reason", "hu": "Indok", "de": "Grund", "ja": "理由"}
BLOCKED = {"en": "⛔ You can't use this bot.", "hu": "⛔ Nem használhatod ezt a botot.", "de": "⛔ Du kannst diesen Bot nicht benutzen.", "ja": "⛔ このボットは利用できません。"}


@dataclass(frozen=True)
class Stop:
    kind: str            # off, maintenance
    name: str = ""       # feature id; "bot" or "shard" for the wider ones
    reason: str = ""


class FeatureStates:
    def __init__(self, bot: Any) -> None:
        self.bot = bot
        self.features: dict[str, dict[str, str]] = {}      # id -> {"state": "off" | "maintenance", "reason": "…"}
        self.shards: dict[int, str] = {}                   # shard -> reason
        self.whole: dict[str, Any] | None = None           # {"reason": "…", "since": ts}
        self.blocked_users: dict[int, str] = {}
        self.blocked_servers: dict[int, str] = {}

    async def load(self) -> None:
        data = await self.bot.db.get_state("features") or {}
        self.features = {k: v for k, v in (data.get("features") or {}).items() if k in FEATURES or k == WEBSITE}
        self.shards = {int(k): str(v) for k, v in (data.get("shards") or {}).items()}
        self.whole = data.get("bot") or None
        blocked = await self.bot.db.get_state("blocked") or {}
        self.blocked_users = {int(k): v for k, v in (blocked.get("users") or {}).items()}
        self.blocked_servers = {int(k): v for k, v in (blocked.get("servers") or {}).items()}

    async def save(self) -> None:
        await self.bot.db.set_state("features", {"features": self.features, "shards": {str(k): v for k, v in self.shards.items()}, "bot": self.whole})

    async def save_blocked(self) -> None:
        await self.bot.db.set_state("blocked", {"users": {str(k): v for k, v in self.blocked_users.items()}, "servers": {str(k): v for k, v in self.blocked_servers.items()}})

    async def maintain(self, on: bool, reason: str = "") -> None:
        self.whole = {"reason": reason, "since": int(time.time())} if on else None
        await self.save()

    # ---------------------------------------------------------------- questions
    def stop(self, feature: str | None) -> Stop | None:
        """Why this feature doesn't run, or None."""
        if not feature:
            return None
        entry = self.features.get(feature)
        if entry:
            return Stop("off" if entry["state"] == "off" else "maintenance", feature, entry.get("reason", ""))
        return None

    def on(self, feature: str) -> bool:
        return self.stop(feature) is None

    def place(self, guild: Any) -> Stop | None:
        """Maintenance of the whole bot, or of the shard this server is on."""
        if self.whole:
            return Stop("maintenance", "bot", str(self.whole.get("reason") or ""))
        shard = getattr(guild, "shard_id", None)
        if isinstance(shard, int) and shard in self.shards:
            return Stop("maintenance", "shard", self.shards[shard])
        return None

    def refuse(self, interaction: Any, feature: str | None) -> Stop | None:
        """For commands and buttons. The bot owner passes every maintenance, but not a switched-off feature."""
        stop = self.stop(feature)
        if stop is None or stop.kind == "maintenance" and Config.is_owner(interaction.user.id):
            stop = None if Config.is_owner(interaction.user.id) else self.place(interaction.guild)
        return stop

    def text(self, stop: Stop, lang: str) -> str:
        at = LANGS.get(lang, 0)
        code = lang if lang in LANGS else "en"
        name = FEATURES[stop.name].names[at] if stop.name in FEATURES else ("Shard" if stop.name == "shard" else "Vantiq")
        text = (MAINTENANCE if stop.kind == "maintenance" else DISABLED)[code].format(name=name)
        return f"{text}\n{REASON[code]}: {discord.utils.escape_mentions(stop.reason)}" if stop.reason else text

    def hidden_cogs(self) -> set[str]:
        """Modules the owner switched off; their commands are left out of every list."""
        return {cog for key, entry in self.features.items() if entry["state"] == "off" and key in FEATURES for cog in FEATURES[key].cogs}

    def public(self) -> dict[str, Any]:
        """For the website: what to hide and what to mark. Never contains anything about single servers."""
        off = [k for k, v in self.features.items() if v["state"] == "off" and k in FEATURES]
        return {"off": off, "docs": [d for k in off for d in FEATURES[k].docs], "maintenance": self.maintenance()}

    def maintenance(self) -> list[dict[str, Any]]:
        out = [{"kind": "bot", "id": "bot", "name": "Vantiq", "reason": self.whole.get("reason") or ""}] if self.whole else []
        out += [{"kind": "shard", "id": str(k), "name": f"Shard #{k}", "reason": v} for k, v in sorted(self.shards.items())]
        for key, entry in self.features.items():
            if entry["state"] == "maintenance":
                name = FEATURES[key].names[1]
                out.append({"kind": "feature", "id": key, "name": name, "reason": entry.get("reason", "")})
        return out

    def paused_pages(self) -> dict[str, str]:
        """Page -> reason, for features under maintenance."""
        return {p: v.get("reason", "") for k, v in self.features.items() if v["state"] == "maintenance" and k in FEATURES for p in FEATURES[k].pages}


def running(bot: Any, feature: str) -> bool:
    """For background loops. True when the bot has no feature states (tests, tools)."""
    states = getattr(bot, "features", None)
    return states.on(feature) if isinstance(states, FeatureStates) else True


def feature_of(command: Any) -> str | None:
    cog = getattr(command, "binding", None)
    return COG_FEATURE.get(getattr(cog, "qualified_name", "") or "")


def feature_of_button(custom_id: str) -> str | None:
    return next((k for k, f in FEATURES.items() if f.buttons and custom_id.startswith(f.buttons)), None)


def gate_components(bot: Any) -> None:
    """Buttons, menus and forms of a stopped feature answer instead of doing something."""
    store = bot._connection._view_store
    if getattr(store, "_vantiq_gate", False):
        return
    original = store.dispatch_view

    def dispatch_view(component_type: int, custom_id: str, interaction: discord.Interaction) -> None:
        states = bot.features
        user_blocked = interaction.user.id in states.blocked_users
        stop = None if user_blocked else states.refuse(interaction, feature_of_button(custom_id))
        if stop is None and not user_blocked:
            original(component_type, custom_id, interaction)
            return
        interaction.extras["stopped"] = True

        async def answer() -> None:
            from bot.core.reply_language import literal
            try:
                lang = await bot.db.get_language(interaction.guild_id) if interaction.guild_id else "en"
                with literal():
                    await interaction.response.send_message(BLOCKED.get(lang, BLOCKED["en"]) if stop is None else states.text(stop, lang), ephemeral=True)
            except discord.HTTPException as exc:
                logger.info("Válasz nem küldhető egy leállított funkció gombjára: %s", exc)
        store.add_task(bot.loop.create_task(answer()))

    store.dispatch_view = dispatch_view
    store._vantiq_gate = True
