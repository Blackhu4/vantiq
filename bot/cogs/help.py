"""/help - built from the registered commands, in the server's language, so it can't go out of date."""
from __future__ import annotations

from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from bot.core.bot import CommunityBot
from bot.core.command_catalog import CATEGORIES, catalog
from bot.core.command_layout import renamed
from bot.core.i18n import meta_text
from bot.core.reply_language import literal
from bot.core.texts import speaker
from bot.services.app_icons import button, icon
from config import Config

TEXT = speaker({
    "title": ("What can {bot} do?", "Mit tud a {bot}?", "Was kann {bot}?", "{bot} でできること"),
    "body": ("**{n} commands** in {g} topics. Pick a topic from the menu, or look up one command with `/help command:`.", "**{n} parancs** {g} témában. Válassz témát a menüből, vagy keress rá egy parancsra: `/help command:`",
             "**{n} Befehle** in {g} Themen. Wähle ein Thema im Menü oder suche einen Befehl mit `/help command:`.", "**{g} 個のテーマに {n} 個のコマンド**。メニューからテーマを選ぶか、`/help command:` で検索してください。"),
    "start": ("New here?", "Új vagy itt?", "Neu hier?", "はじめての方へ"),
    "start_admin": ("`/setup` shows what is on and turns modules on step by step.\n`/language` changes the bot's language, even for one channel.\n`/settings` has everything finer.",
                    "`/setup` megmutatja, mi van bekapcsolva, és lépésről lépésre segít.\n`/language` átállítja a bot nyelvét, akár csak egy csatornában.\n`/settings`: minden részletesebb beállítás.",
                    "`/setup` zeigt, was an ist, und hilft Schritt für Schritt.\n`/language` ändert die Sprache des Bots, auch nur für einen Kanal.\n`/settings` hat alle feineren Einstellungen.",
                    "`/setup` で現在の状態を確認し、順番に設定できます。\n`/language` で言語を変更できます（チャンネルごとも可能）。\n`/settings` で細かい設定を変更できます。"),
    "start_member": ("`/rank` shows your level, `/eco daily` gives you coins.\n`/game` has quick games, `/roleplay` is for your friends.\n`/play` starts music in your voice channel.",
                     "`/rank` megmutatja a szinted, `/eco daily` érméket ad.\n`/game` gyors játékok, `/roleplay` a barátaiddal.\n`/play` zenét indít a hangcsatornádban.",
                     "`/rank` zeigt dein Level, `/eco daily` gibt dir Münzen.\n`/game` hat schnelle Spiele, `/roleplay` etwas für dich und deine Freunde.\n`/play` startet Musik in deinem Sprachkanal.",
                     "`/rank` でレベルを確認、`/eco daily` でコインを獲得。\n`/game` でミニゲーム、`/roleplay` で友達と楽しもう。\n`/play` でボイスチャンネルに音楽を流せます。"),
    "pick": ("Choose a topic", "Válassz témát", "Thema wählen", "テーマを選ぶ"),
    "count": ("{n} commands", "{n} parancs", "{n} Befehle", "{n} 個のコマンド"),
    "admin": ("{lock} = needs a moderator or admin permission", "{lock} = moderátori vagy admin jog kell hozzá", "{lock} = braucht Moderator- oder Adminrechte", "{lock} = モデレーターまたは管理者の権限が必要"),
    "page": ("Page {a} of {b}", "{a}. oldal, összesen {b}", "Seite {a} von {b}", "{a} / {b} ページ"),
    "home": ("Start", "Kezdőlap", "Start", "ホーム"),
    "support": ("Help server", "Segítség", "Hilfe-Server", "サポート"),
    "own": ("Only the person who used /help can change this menu.", "Ezt a menüt csak az tudja kezelni, aki a /help parancsot kiadta.", "Dieses Menü kann nur die Person bedienen, die /help benutzt hat.", "このメニューは /help を使った本人だけが操作できます。"),
    "missing": ("❌ There is no command like `{name}`. Pick one from the list while typing.", "❌ Nincs ilyen parancs: `{name}`. Gépelés közben válassz a listából.", "❌ Den Befehl `{name}` gibt es nicht. Wähle beim Tippen einen aus der Liste.", "❌ `{name}` というコマンドはありません。入力中に一覧から選んでください。"),
    "use": ("How to use it", "Használat", "So geht es", "使い方"),
    "options": ("Options", "Lehetőségek", "Optionen", "オプション"),
    "optional": ("optional", "nem kötelező", "optional", "任意"),
    "subs": ("Commands in this group", "A csoport parancsai", "Befehle in dieser Gruppe", "このグループのコマンド"),
    "mod": ("Needs a moderator or admin permission.", "Moderátori vagy admin jog kell hozzá.", "Braucht Moderator- oder Adminrechte.", "モデレーターまたは管理者の権限が必要です。"),
})
PAGE = 12

def groups(tree: app_commands.CommandTree, lang: str, personal: bool = False) -> list[dict]:
    """[{icon, name, commands: [(name, description, needs permission)]}] - empty topics are left out."""
    at = {"hu": 1, "de": 2, "ja": 3}.get(lang, 0)
    out = [{"icon": picture, "name": names[at], "commands": []} for picture, names, _commands in CATEGORIES]
    for item in catalog(tree):
        if not item["group"] and (item["everywhere"] or not personal):
            out[item["order"]]["commands"].append((item["name"], item["description"].get(lang) or item["description"]["en"], item["restricted"]))
    return [g for g in out if g["commands"]]


def topic_pages(group: dict) -> int:
    return max(1, -(-len(group["commands"]) // PAGE))


def _marks(lock: bool) -> str:
    return " " + icon("lock") if lock else ""


def topic_text(group: dict, lang: str, page: int = 0) -> tuple[str, str, str]:
    """Heading, list and small print of one topic."""
    rows = group["commands"][page * PAGE:(page + 1) * PAGE]
    lines = [f"**/{name}**{_marks(lock)}\n-# {text}" for name, text, lock in rows]
    many = topic_pages(group)
    foot = [TEXT(lang, "admin", lock=icon("lock"))] if any(r[2] for r in rows) else []
    foot += [TEXT(lang, "page", a=page + 1, b=many)] if many > 1 else []
    return f"## {icon(group['icon'])} {group['name']}", "\n".join(lines)[:3000], " · ".join(foot)


def home_text(bot: CommunityBot, data: list[dict], lang: str, admin: bool) -> tuple[str, str, str]:
    head = f"## {TEXT(lang, 'title', bot=bot.user.display_name if bot.user else 'Vantiq')}\n" + TEXT(lang, "body", n=sum(len(g["commands"]) for g in data), g=len(data))
    return head, f"### {TEXT(lang, 'start')}\n" + TEXT(lang, "start_admin" if admin else "start_member"), " · ".join(f"{icon(g['icon'])} {g['name']}" for g in data)


def command_text(tree: app_commands.CommandTree, data: list[dict], name: str, lang: str) -> str | None:
    """One command or one group: what it does and what can be filled in."""
    name = name.strip().lstrip("/").lower()
    if tree.get_command(name.split(" ")[0]) is None:
        name = renamed(name)   # the name from before 1.4.0
    for group in data:
        found = next((c for c in group["commands"] if c[0] == name), None)
        subs = [c for c in group["commands"] if c[0].startswith(name + " ")]
        if found is None and not subs:
            continue
        head = f"## {icon(group['icon'])} /{name}\n"
        if found is None:
            return (head + f"**{TEXT(lang, 'subs')}**\n" + "\n".join(f"`/{n}`{_marks(lock)} {text}" for n, text, lock in subs))[:3900]
        command = tree.get_command(name.split()[0])
        for part in name.split()[1:]:
            command = command.get_command(part) if isinstance(command, app_commands.Group) else None
        params = command.parameters if isinstance(command, app_commands.Command) else []
        usage = f"/{name} " + " ".join(f"({p.display_name})" if p.required else f"[{p.display_name}]" for p in params)
        out = f"{head}{found[1]}\n\n**{TEXT(lang, 'use')}**\n```{usage.strip()}```"
        words = [f"**{p.display_name}**{'' if p.required else ' (' + TEXT(lang, 'optional') + ')'}: {meta_text(str(p.description), lang, p.name)}" for p in params]
        if words:
            out += f"\n**{TEXT(lang, 'options')}**\n" + "\n".join(words)
        return (out + (f"\n\n{icon('lock')} {TEXT(lang, 'mod')}" if found[2] else ""))[:3900]
    return None


def link_buttons(lang: str) -> list[discord.ui.Button]:
    out = []
    if Config.SUPPORT_URL.startswith("https://"):
        out.append(discord.ui.Button(label=TEXT(lang, "support"), url=Config.SUPPORT_URL))
    return out


class HelpSelect(discord.ui.Select):
    def __init__(self, data: list[dict], lang: str, current: int | None = None) -> None:
        super().__init__(placeholder=TEXT(lang, "pick"), options=[
            discord.SelectOption(label=g["name"], value=str(i), emoji=button(g["icon"]), description=TEXT(lang, "count", n=len(g["commands"])), default=i == current) for i, g in enumerate(data[:25])])

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.view.go(interaction, int(self.values[0]), 0)  # type: ignore[union-attr]


class _Menu:
    """What both looks of the menu share: who may use it and where its buttons lead."""

    def setup(self, bot: CommunityBot, author_id: int, data: list[dict], lang: str, admin: bool, topic: int | None, page: int) -> None:
        self.bot, self.author_id, self.data, self.lang, self.admin, self.topic, self.page = bot, author_id, data, lang, admin, topic, page

    def arrows(self) -> list[discord.ui.Button]:
        if self.topic is None:
            return []
        out, many = [self.arrow("home", None, 0, TEXT(self.lang, "home"))], topic_pages(self.data[self.topic])
        if many > 1:
            out += [self.arrow("back", self.topic, self.page - 1, off=self.page == 0), self.arrow("forward", self.topic, self.page + 1, off=self.page + 1 >= many)]
        return out

    def arrow(self, picture: str, topic: int | None, page: int, label: str | None = None, off: bool = False) -> discord.ui.Button:
        async def press(interaction: discord.Interaction) -> None:
            await self.go(interaction, topic, page)
        item: discord.ui.Button = discord.ui.Button(emoji=button(picture), label=label, style=discord.ButtonStyle.secondary, disabled=off)
        item.callback = press  # type: ignore[method-assign]
        return item

    def texts(self) -> tuple[str, str, str]:
        return home_text(self.bot, self.data, self.lang, self.admin) if self.topic is None else topic_text(self.data[self.topic], self.lang, self.page)

    async def go(self, interaction: discord.Interaction, topic: int | None, page: int) -> None:
        with literal():
            await interaction.response.edit_message(**menu(self.bot, self.author_id, self.data, self.lang, self.admin, topic, page))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.author_id:
            return True
        await interaction.response.send_message(TEXT(self.lang, "own"), ephemeral=True)
        return False


class HelpLayout(_Menu, discord.ui.LayoutView):
    """Discord's newer message layout: text, lines, menu and buttons in one card."""

    def __init__(self, bot: CommunityBot, author_id: int, data: list[dict], lang: str = "en", admin: bool = False, topic: int | None = None, page: int = 0) -> None:
        super().__init__(timeout=600)
        self.setup(bot, author_id, data, lang, admin, topic, page)
        head, body, foot = self.texts()
        card = discord.ui.Container(accent_colour=Config.COLOR_PRIMARY)
        avatar = str(bot.user.display_avatar.url) if bot.user and topic is None else ""
        card.add_item(discord.ui.Section(discord.ui.TextDisplay(head), accessory=discord.ui.Thumbnail(avatar)) if avatar.startswith("http") else discord.ui.TextDisplay(head))
        for text in (body, foot and "-# " + foot):
            if text:
                card.add_item(discord.ui.Separator()).add_item(discord.ui.TextDisplay(text))
        card.add_item(discord.ui.ActionRow(HelpSelect(data, lang, topic)))
        for buttons in (self.arrows(), link_buttons(lang)):
            if buttons:
                card.add_item(discord.ui.ActionRow(*buttons))
        self.add_item(card)


class HelpView(_Menu, discord.ui.View):
    """The same menu as an embed, for servers of a custom instance that doesn't know the newer layout."""

    def __init__(self, bot: CommunityBot, author_id: int, data: list[dict], lang: str = "en", admin: bool = False, topic: int | None = None, page: int = 0) -> None:
        super().__init__(timeout=600)
        self.setup(bot, author_id, data, lang, admin, topic, page)
        self.add_item(HelpSelect(data, lang, topic))
        for row, buttons in ((1, self.arrows()), (2, link_buttons(lang))):
            for item in buttons:
                item.row = row
                self.add_item(item)

    def card(self) -> discord.Embed:
        head, body, foot = self.texts()
        return discord.Embed(description=f"{head}\n\n{body}" + (f"\n\n-# {foot}" if foot else ""), color=Config.COLOR_PRIMARY)


def menu(bot: CommunityBot, *args: Any) -> dict[str, Any]:
    """The arguments of send_message / edit_message."""
    if not Config.is_custom_instance():
        return {"view": HelpLayout(bot, *args)}
    view = HelpView(bot, *args)
    return {"embed": view.card(), "view": view}


class HelpCog(commands.Cog, name="Súgó"):
    """Kezdőlap, témák és egy-egy parancs részletei."""

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot

    async def names(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        lang = await self.bot.db.get_language(interaction.guild_id)
        want = current.strip().lstrip("/").lower()
        rows = [c for g in groups(self.bot.tree, lang, not interaction.guild_id) for c in g["commands"]]
        rows = sorted((c for c in rows if want in c[0] or want in c[1].lower()), key=lambda c: (not c[0].startswith(want), want not in c[0], c[0]))
        return [app_commands.Choice(name=f"/{n} - {text}"[:100], value=n) for n, text, _lock in rows[:25]]

    @app_commands.command(name="help", description="Interaktív súgó menü megnyitása.")
    @app_commands.describe(command="Show the details of one command")
    @app_commands.autocomplete(command=names)
    async def help_command(self, interaction: discord.Interaction, command: str | None = None) -> None:
        lang = await self.bot.db.get_language(interaction.guild_id)
        data = groups(self.bot.tree, lang, not interaction.guild_id)
        admin = bool(interaction.guild_id and interaction.permissions.manage_guild)
        with literal():
            if command:
                text = command_text(self.bot.tree, data, command, lang)
                await interaction.response.send_message(**({"embed": discord.Embed(description=text, color=Config.COLOR_PRIMARY)} if text else {"content": TEXT(lang, "missing", name=command[:60].replace("`", ""))}), ephemeral=True)
                return
            await interaction.response.send_message(**menu(self.bot, interaction.user.id, data, lang, admin), ephemeral=True)


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(HelpCog(bot))
