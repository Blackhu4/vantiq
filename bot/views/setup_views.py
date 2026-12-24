"""/setup: what is on, what is missing, and the basic settings of every module. The rest is in /settings."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import discord

from bot.core.features import running
from bot.core.reply_language import literal
from bot.core.texts import speaker
from bot.services import extras
from config import Config

COLOR = 0x8B7CFF
TEXT = speaker({
    "title": ("⚙️ Set up {bot}", "⚙️ {bot} beállítása", "⚙️ {bot} einrichten", "⚙️ {bot} の設定"),
    "intro": ("Pick a module from the menu, choose its channel and turn it on. You can change everything later.", "Válassz egy modult a menüből, add meg a csatornáját, és kapcsold be. Később bármit megváltoztathatsz.",
              "Wähle ein Modul aus dem Menü, gib seinen Kanal an und schalte es ein. Du kannst später alles ändern.", "メニューから機能を選び、チャンネルを指定してオンにしてください。後からいつでも変更できます。"),
    "progress": ("**{on} of {all}** modules are on", "**{all}** modulból **{on}** van bekapcsolva", "**{on} von {all}** Modulen sind an", "**{all}** 個中 **{on}** 個の機能がオン"),
    "first": ("Good first steps", "Ezekkel érdemes kezdeni", "Gute erste Schritte", "最初におすすめ"),
    "on": ("Turned on", "Bekapcsolva", "Eingeschaltet", "オン"),
    "half": ("On, but needs a channel", "Bekapcsolva, de hiányzik a csatorna", "An, aber ohne Kanal", "オン（チャンネル未設定）"),
    "offs": ("Turned off", "Kikapcsolva", "Ausgeschaltet", "オフ"),
    "nothing": ("Nothing yet", "Még semmi", "Noch nichts", "まだありません"),
    "lang": ("The bot's language here: **{name}** (`/language`)", "A bot nyelve itt: **{name}** (`/language`)", "Sprache des Bots hier: **{name}** (`/language`)", "このサーバーの言語: **{name}**（`/language`）"),
    "pick": ("Choose a module", "Válassz modult", "Modul wählen", "機能を選ぶ"),
    "state": ("**State:** {x}", "**Állapot:** {x}", "**Status:** {x}", "**状態:** {x}"),
    "s_on": ("🟢 on", "🟢 bekapcsolva", "🟢 an", "🟢 オン"),
    "s_off": ("⚪ off", "⚪ kikapcsolva", "⚪ aus", "⚪ オフ"),
    "s_half": ("🟡 choose a channel", "🟡 válassz csatornát", "🟡 Kanal wählen", "🟡 チャンネルを選んでください"),
    "channel": ("**Channel:** {x}", "**Csatorna:** {x}", "**Kanal:** {x}", "**チャンネル:** {x}"),
    "role": ("**Role:** {x}", "**Rang:** {x}", "**Rolle:** {x}", "**ロール:** {x}"),
    "unset": ("not chosen", "nincs megadva", "nicht gewählt", "未設定"),
    "commands": ("**Commands:** {x}", "**Parancsok:** {x}", "**Befehle:** {x}", "**コマンド:** {x}"),
    "b_on": ("Turn on", "Bekapcsolás", "Einschalten", "オンにする"),
    "b_off": ("Turn off", "Kikapcsolás", "Ausschalten", "オフにする"),
    "b_back": ("Overview", "Áttekintés", "Übersicht", "一覧に戻る"),
    "b_support": ("Help server", "Segítség", "Hilfe-Server", "サポート"),
    "p_channel": ("Choose the channel", "Válaszd ki a csatornát", "Kanal wählen", "チャンネルを選ぶ"),
    "p_role": ("Choose the role", "Válaszd ki a rangot", "Rolle wählen", "ロールを選ぶ"),
    "rights": ("⚠️ I'm not allowed to write in {x}. Check my permissions there.", "⚠️ Nincs jogom írni ide: {x}. Nézd meg ott a jogaimat.", "⚠️ Ich darf in {x} nicht schreiben. Prüfe dort meine Rechte.", "⚠️ {x} に書き込む権限がありません。権限を確認してください。"),
    "own": ("Only the person who used /setup can use this menu.", "Ezt a menüt csak az kezelheti, aki a /setup parancsot kiadta.", "Dieses Menü kann nur die Person bedienen, die /setup benutzt hat.", "このメニューは /setup を使った本人だけが操作できます。"),
    "admin": ("You need the Administrator permission.", "Ehhez Adminisztrátor jogosultság kell.", "Dafür brauchst du Administratorrechte.", "管理者権限が必要です。"),
})


@dataclass(frozen=True)
class Module:
    emoji: str
    names: tuple[str, str, str, str]
    texts: tuple[str, str, str, str]
    feature: str
    cog: str                        # file in bot/cogs
    store: str                      # which settings table
    switch: str | None = None       # on/off field
    channel: str | None = None
    role: str | None = None
    commands: str = ""
    first: bool = False             # shown as a first step
    voice: bool = False
    locked: bool = False            # only shown here: turning it on needs its own checks (/verify setup)


MODULES: dict[str, Module] = {
    "welcome": Module("👋", ("Welcome messages", "Üdvözlő üzenetek", "Willkommensnachrichten", "ウェルカムメッセージ"),
                      ("Greets new members with a message, plain text or a picture.", "Üzenettel, sima szöveggel vagy képpel köszönti az új tagokat.", "Begrüßt neue Mitglieder mit einer Nachricht, Text oder einem Bild.", "新しいメンバーをメッセージや画像で歓迎します。"),
                      "welcome", "welcome", "guild", "welcome_enabled", "welcome_channel_id", None, "/welcome · /autorole", True),
    "goodbye": Module("🚪", ("Goodbye messages", "Búcsúüzenetek", "Abschiedsnachrichten", "お別れメッセージ"),
                      ("Tells the server when somebody leaves.", "Jelzi, ha valaki kilép a szerverről.", "Meldet, wenn jemand den Server verlässt.", "メンバーの退出をお知らせします。"), "welcome", "welcome", "guild", "goodbye_enabled", "goodbye_channel_id"),
    "logs": Module("📜", ("Server log", "Szerver napló", "Server-Protokoll", "サーバーログ"),
                   ("Records deleted and edited messages, joins, roles and punishments.", "Naplózza a törölt és szerkesztett üzeneteket, a belépéseket, a rangokat és a büntetéseket.", "Protokolliert gelöschte und bearbeitete Nachrichten, Beitritte, Rollen und Strafen.", "削除・編集されたメッセージ、参加、ロール、処分を記録します。"),
                   "logs", "logging", "guild", None, "log_channel_id", None, "/logs", True),
    "automod": Module("🛡️", ("AutoMod", "AutoMod", "AutoMod", "AutoMod"),
                      ("Removes spam, scam links, invites and bad words.", "Törli a spamet, az átverős linkeket, a meghívókat és a csúnya szavakat.", "Entfernt Spam, Betrugslinks, Einladungen und Schimpfwörter.", "スパム、詐欺リンク、招待、不適切な言葉を削除します。"), "automod", "automod", "automod", "enabled", None, None, "/automod", True),
    "antiraid": Module("🚨", ("Anti-Raid", "Anti-Raid", "Anti-Raid", "Anti-Raid"),
                       ("Protects the server when many accounts join at once.", "Megvédi a szervert, ha egyszerre sok fiók lép be.", "Schützt den Server, wenn viele Konten auf einmal beitreten.", "大量参加からサーバーを守ります。"), "automod", "automod", "guild", "antiraid_enabled", None, None, "/antiraid"),
    "verify": Module("✅", ("Verification", "Verifikáció", "Verifizierung", "認証"),
                     ("New members get their role after a short check. `/verify setup` sends the panel.", "Az új tagok egy rövid ellenőrzés után kapnak rangot. A panelt a `/verify setup` küldi ki.",
                      "Neue Mitglieder bekommen ihre Rolle nach einer kurzen Prüfung. `/verify setup` sendet das Panel.", "簡単な確認の後にロールを付与します。パネルは `/verify setup` で送信できます。"),
                     "verification", "verification", "extras", "verify_enabled", "verify_channel_id", "verify_role_id", "/verify setup · /verify status", locked=True),
    "tickets": Module("🎫", ("Tickets", "Ticketek", "Tickets", "チケット"),
                      ("Private support channels. Choose who answers them, then send a panel with `/ticket panel`.", "Privát ügyfélszolgálati csatornák. Válaszd ki, ki válaszol rájuk, majd küldj ki egy panelt: `/ticket panel`.",
                       "Private Support-Kanäle. Wähle, wer sie beantwortet, und sende ein Panel mit `/ticket panel`.", "非公開のサポートチャンネル。担当ロールを選び、`/ticket panel` でパネルを送信してください。"), "tickets", "tickets", "guild", None, "ticket_log_channel_id", "ticket_staff_role_id", "/ticket", True),
    "suggest": Module("💡", ("Suggestions", "Javaslatok", "Vorschläge", "提案"), ("Members send ideas with `/suggest`, everybody can vote.", "A tagok a `/suggest` paranccsal küldenek ötleteket, és bárki szavazhat.", "Mitglieder senden Ideen mit `/suggest`, alle können abstimmen.", "`/suggest` で提案を送り、みんなで投票できます。"),
                      "suggestions", "suggestions", "guild", None, "suggestions_channel_id", None, "/suggest"),
    "levels": Module("⭐", ("Levels", "Szintek", "Level", "レベル"), ("Members get XP for chatting and talking. Without a channel, the message appears where they wrote.", "A tagok XP-t kapnak az írásért és a beszélgetésért. Csatorna nélkül ott jelenik meg az üzenet, ahol írtak.",
                     "Mitglieder bekommen XP fürs Schreiben und Sprechen. Ohne Kanal erscheint die Nachricht dort, wo sie geschrieben haben.", "チャットや通話で XP がもらえます。チャンネル未設定なら、その場に通知します。"), "levels", "levels", "guild", "levels_enabled", "level_channel_id", None, "/rank · /leaderboard · /xp"),
    "economy": Module("💰", ("Economy", "Gazdaság", "Wirtschaft", "経済"), ("Coins, daily rewards, a shop and small games.", "Érmék, napi jutalom, bolt és kis játékok.", "Münzen, tägliche Belohnung, Shop und kleine Spiele.", "コイン、デイリー報酬、ショップ、ミニゲーム。"), "economy", "economy", "guild", "economy_enabled", None, None, "/daily · /eco shop · /eco games"),
    "question": Module("❓", ("Question of the day", "Napi kérdés", "Frage des Tages", "今日の質問"), ("A question every day: opinions, trivia, guess the song or the number, and questions from members.", "Minden nap egy kérdés: vélemények, kvíz, találd ki a számot vagy az előadót, és a tagok kérdései.",
                       "Jeden Tag eine Frage: Meinungen, Trivia, Lieder raten und Fragen von Mitgliedern.", "毎日の質問: 意見、クイズ、曲当て、メンバーからの質問。"), "question", "question", "extras", "question_enabled", "question_channel_id", "question_role_id", "/question", True),
    "birthdays": Module("🎂", ("Birthdays", "Születésnapok", "Geburtstage", "誕生日"), ("Greets members on their birthday and gives them a role for the day.", "Köszönti a tagokat a születésnapjukon, és aznapra rangot ad.", "Gratuliert zum Geburtstag und vergibt eine Rolle für den Tag.", "誕生日を祝い、その日限りのロールを付けます。"),
                        "birthdays", "birthdays", "birthday", "enabled", "channel_id", "role_id", "/birthday"),
    "namedays": Module("🌼", ("Name days", "Névnapok", "Namenstage", "聖名祝日"), ("Posts whose name day it is and greets members with that name.", "Kiírja, kinek van névnapja, és köszönti az ilyen nevű tagokat.", "Zeigt, wer Namenstag hat, und gratuliert Mitgliedern mit diesem Namen.", "その日の聖名祝日を投稿し、該当メンバーを祝います。"),
                       "namedays", "namedays", "extras", "nameday_enabled", "nameday_channel_id", "nameday_role_id", "/nameday"),
    "invites": Module("📨", ("Invite logger", "Meghívó napló", "Einladungsprotokoll", "招待ログ"), ("Shows who invited each new member and counts the invites.", "Megmutatja, ki hívta meg az új tagokat, és számolja a meghívásokat.", "Zeigt, wer neue Mitglieder eingeladen hat, und zählt die Einladungen.", "新メンバーの招待者を表示し、招待数を数えます。"),
                      "invites", "invites", "extras", "invites_enabled", "invites_channel_id", None, "/invites"),
    "starboard": Module("🌟", ("Starboard", "Starboard", "Starboard", "スターボード"), ("Collects messages with enough star reactions in one channel.", "Egy csatornába gyűjti a sok csillagot kapott üzeneteket.", "Sammelt Nachrichten mit genug Sternen in einem Kanal.", "星が多く付いたメッセージを 1 つのチャンネルに集めます。"),
                        "starboard", "starboard", "starboard", "enabled", "channel_id", None, "/starboard"),
    "voice": Module("🔊", ("Voicemaster", "Voicemaster", "Voicemaster", "Voicemaster"), ("Joining this voice channel creates a private room for the member.", "Aki belép ebbe a hangcsatornába, saját szobát kap.", "Wer diesem Sprachkanal beitritt, bekommt einen eigenen Raum.", "このボイスチャンネルに入ると、専用の部屋が作られます。"),
                    "tempvoice", "tempvoice", "guild", None, "tempvoice_channel_id", None, "/voice", voice=True),
    "bump": Module("🚀", ("Bump reminder", "Bump emlékeztető", "Bump-Erinnerung", "バンプ通知"), ("Reminds the server when it can be bumped again on DISBOARD.", "Szól, amikor a szerver újra bumpolható a DISBOARD-on.", "Erinnert, wenn der Server auf DISBOARD wieder gebumpt werden kann.", "DISBOARD で再度バンプできる時にお知らせします。"),
                   "bumps", "bumps", "bump", "enabled", "channel_id", "ping_role_id", "/bump"),
}
_AT = {"hu": 1, "de": 2, "ja": 3}
_GET = {"guild": "get_guild_settings", "extras": "", "automod": "get_automod_config", "birthday": "get_birthday_settings", "starboard": "get_starboard_settings", "bump": "get_bump_settings"}
_SET = {"guild": "update_guild_settings", "extras": "update_extras", "automod": "update_automod_config", "birthday": "update_birthday_settings", "starboard": "update_starboard_settings", "bump": "update_bump_settings"}


async def values(db: Any, guild_id: int, store: str) -> dict[str, Any]:
    return await extras.load(db, guild_id) if store == "extras" else dict(await getattr(db, _GET[store])(guild_id) or {})


def status(module: Module, data: dict[str, Any]) -> str:
    """on, off or half (turned on, but the channel it needs is missing)."""
    channel = bool(module.channel and data.get(module.channel))
    if module.switch is None:
        return "on" if channel else "off"
    if not data.get(module.switch):
        return "off"
    return "on" if channel or module.channel is None or module.feature == "levels" else "half"


def loaded(module: Module) -> bool:
    return module.cog.lower() not in Config.DISABLED_MODULES


async def load(bot: Any, guild_id: int) -> dict[str, str]:
    """State of every module that this bot offers."""
    stores = {s: await values(bot.db, guild_id, s) for s in {m.store for m in MODULES.values()}}
    return {key: status(m, stores[m.store]) for key, m in MODULES.items() if running(bot, m.feature) and loaded(m)}


async def home(bot: Any, guild: discord.Guild, lang: str) -> discord.Embed:
    from bot.core.i18n import LANGUAGES
    states, at = await load(bot, guild.id), _AT.get(lang, 0)
    name = lambda key: f"{MODULES[key].emoji} {MODULES[key].names[at]}"  # noqa: E731
    on = [k for k, s in states.items() if s != "off"]
    bar = round(len(on) / max(1, len(states)) * 12)
    card = discord.Embed(title=TEXT(lang, "title", bot=bot.user.display_name if bot.user else "Vantiq"), color=COLOR,
                         description=f"{TEXT(lang, 'intro')}\n\n{TEXT(lang, 'progress', on=len(on), all=len(states))}\n`{'█' * bar}{'░' * (12 - bar)}`\n{TEXT(lang, 'lang', name=LANGUAGES.get(lang, 'English'))}")
    steps = [k for k, s in states.items() if MODULES[k].first and s != "on"]
    if steps:
        card.add_field(name="🚀 " + TEXT(lang, "first"), value="\n".join(f"**{i}.** {name(k)}" for i, k in enumerate(steps, 1)), inline=False)
    for key, mark, state in (("on", "🟢", "on"), ("half", "🟡", "half"), ("offs", "⚪", "off")):
        rows = [name(k) for k, s in states.items() if s == state]
        if rows or state == "on":
            card.add_field(name=f"{mark} {TEXT(lang, key)}", value=("\n" if state != "off" else " · ").join(rows)[:1024] or TEXT(lang, "nothing"), inline=False)
    if guild.icon:
        card.set_thumbnail(url=guild.icon.url)
    return card


async def page(bot: Any, guild: discord.Guild, lang: str, key: str) -> tuple[discord.Embed, dict[str, Any], str]:
    module, at = MODULES[key], _AT.get(lang, 0)
    data = await values(bot.db, guild.id, module.store)
    state = status(module, data)
    lines = [module.texts[at], "", TEXT(lang, "state", x=TEXT(lang, f"s_{state}"))]
    channel = guild.get_channel(int(data.get(module.channel) or 0)) if module.channel else None
    if module.channel:
        lines.append(TEXT(lang, "channel", x=channel.mention if channel else TEXT(lang, "unset")))
    if module.role:
        role = guild.get_role(int(data.get(module.role) or 0))
        lines.append(TEXT(lang, "role", x=role.mention if role else TEXT(lang, "unset")))
    if module.commands:
        lines.append(TEXT(lang, "commands", x=" · ".join(f"`{c}`" for c in module.commands.split(" · "))))
    if isinstance(channel, discord.TextChannel) and guild.me and not channel.permissions_for(guild.me).send_messages:
        lines += ["", TEXT(lang, "rights", x=channel.mention)]
    return discord.Embed(title=f"{module.emoji} {module.names[at]}", description="\n".join(lines), color=0x3FB950 if state == "on" else 0xF2C037 if state == "half" else COLOR), data, state


class ModuleSelect(discord.ui.Select):
    def __init__(self, lang: str, states: dict[str, str], current: str | None) -> None:
        at = _AT.get(lang, 0)
        marks = {"on": "🟢", "half": "🟡", "off": "⚪"}
        super().__init__(placeholder=TEXT(lang, "pick"), row=0, options=[
            discord.SelectOption(label=MODULES[k].names[at], value=k, emoji=MODULES[k].emoji, description=f"{marks[s]} {MODULES[k].texts[at]}"[:100], default=k == current) for k, s in list(states.items())[:25]])

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.view.show(interaction, self.values[0])  # type: ignore[union-attr]


class SetupView(discord.ui.View):
    """Overview and module pages in one message."""

    def __init__(self, author_id: int, language: str, states: dict[str, str], key: str | None = None, state: str = "off") -> None:
        super().__init__(timeout=600)
        self.author_id, self.language, self.key = author_id, language, key
        self.add_item(ModuleSelect(language, states, key))
        if key:
            module = MODULES[key]
            if module.channel and not module.locked:
                self.pick(discord.ui.ChannelSelect(placeholder=TEXT(language, "p_channel"), row=1, channel_types=[discord.ChannelType.voice] if module.voice else [discord.ChannelType.text, discord.ChannelType.news]), module.channel)
            if module.role and not module.locked:
                self.pick(discord.ui.RoleSelect(placeholder=TEXT(language, "p_role"), row=2), module.role)
            if module.switch and not module.locked:
                button: discord.ui.Button = discord.ui.Button(label=TEXT(language, "b_on" if state == "off" else "b_off"), style=discord.ButtonStyle.success if state == "off" else discord.ButtonStyle.danger, row=3)
                button.callback = self.toggle  # type: ignore[method-assign]
                self.add_item(button)
            back: discord.ui.Button = discord.ui.Button(label=TEXT(language, "b_back"), emoji="↩️", style=discord.ButtonStyle.secondary, row=3)
            back.callback = self.overview  # type: ignore[method-assign]
            self.add_item(back)
        if not key and Config.SUPPORT_URL.startswith("https://"):
            self.add_item(discord.ui.Button(label=TEXT(language, "b_support"), url=Config.SUPPORT_URL, row=3))

    def pick(self, item: Any, field: str) -> None:
        async def chosen(interaction: discord.Interaction) -> None:
            await self.save(interaction, **{field: item.values[0].id})
        item.callback = chosen
        self.add_item(item)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        problem = "own" if interaction.user.id != self.author_id else None if interaction.permissions.administrator else "admin"
        if problem:
            await interaction.response.send_message(TEXT(self.language, problem), ephemeral=True)
        return problem is None

    async def save(self, interaction: discord.Interaction, **changes: Any) -> None:
        bot, guild_id, module = interaction.client, interaction.guild_id, MODULES[self.key or ""]
        await getattr(bot.db, _SET[module.store])(guild_id, **changes)  # type: ignore[attr-defined]
        if module.store in ("guild", "extras", "automod"):   # some cogs keep a copy of their settings
            for name in ("Szerver Logok", "AutoMod"):
                cog = bot.get_cog(name)  # type: ignore[attr-defined]
                if cog is not None and hasattr(cog, "invalidate"):
                    cog.invalidate(guild_id)
        await self.show(interaction, self.key)

    async def toggle(self, interaction: discord.Interaction) -> None:
        module = MODULES[self.key or ""]
        data = await values(interaction.client.db, interaction.guild_id, module.store)  # type: ignore[attr-defined]
        await self.save(interaction, **{module.switch: 0 if data.get(module.switch) else 1})

    async def overview(self, interaction: discord.Interaction) -> None:
        await self.show(interaction, None)

    async def show(self, interaction: discord.Interaction, key: str | None) -> None:
        bot, guild = interaction.client, interaction.guild
        lang = await bot.db.get_language(guild.id)  # type: ignore[attr-defined]
        card, state = await home(bot, guild, lang), "off"
        if key:
            card, _data, state = await page(bot, guild, lang, key)
        with literal():
            await interaction.response.edit_message(embed=card, view=SetupView(self.author_id, lang, await load(bot, guild.id), key, state))
