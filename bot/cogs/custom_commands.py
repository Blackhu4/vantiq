"""/command - the server's own slash commands."""
from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from bot.core.bot import CommunityBot
from bot.core.reply_language import literal, translate
from bot.core.texts import speaker
from bot.services import custom_commands as cc
from config import Config

TEXT = speaker({
    "saved": ("✅ `/{name}` is ready. It shows up in Discord's list in a few seconds.", "✅ A `/{name}` kész. Néhány másodperc múlva megjelenik a Discord listájában.", "✅ `/{name}` ist fertig und erscheint in ein paar Sekunden in der Liste.", "✅ `/{name}` を保存しました。数秒後に一覧に表示されます。"),
    "gone": ("🗑️ `/{name}` was deleted.", "🗑️ A `/{name}` törölve.", "🗑️ `/{name}` wurde gelöscht.", "🗑️ `/{name}` を削除しました。"),
    "none": ("There is no such command.", "Nincs ilyen parancs.", "Diesen Befehl gibt es nicht.", "そのコマンドはありません。"),
    "title": ("This server's commands", "A szerver saját parancsai", "Befehle dieses Servers", "このサーバーのコマンド"),
    "empty": ("No commands yet. Create one with `/command create`.", "Még nincs parancs. Hozz létre egyet: `/command create`.", "Noch keine Befehle. Erstelle einen mit `/command create`.", "まだありません。`/command create` で作成できます。"),
    "row": ("used {n} times", "{n} alkalommal használták", "{n}-mal benutzt", "使用 {n} 回"),
    "foot": ("{a} of {b} commands", "{b} parancsból {a} használatban", "{a} von {b} Befehlen", "{b} 個中 {a} 個"),
    "vars": ("Variables: {v}", "Változók: {v}", "Variablen: {v}", "変数：{v}"),
})


class CustomCommandsCog(commands.Cog, name="Saját parancsok"):
    """A szerver saját parancsai."""

    command = app_commands.Group(name="command", description="Your server's own slash commands.", default_permissions=discord.Permissions(manage_guild=True), guild_only=True)

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot

    async def names(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        rows = await cc.items(self.bot.db, interaction.guild_id or 0)
        return [app_commands.Choice(name=f"/{r['name']}", value=r["name"]) for r in rows if current.lower().lstrip("/") in r["name"]][:25]

    @command.command(name="create", description="Create a command, or give an existing one a new answer.")
    @app_commands.describe(name="Name without the slash", answer="What the bot replies. {mention}, {server} and other variables work", embed="Send the answer in a box?", title="Title of the box",
                           description="Short text in Discord's command list", private="Show the answer only to the member who used it?")
    async def create(self, interaction: discord.Interaction, name: app_commands.Range[str, 1, 32], answer: app_commands.Range[str, 1, 2000], embed: bool = False, title: app_commands.Range[str, 1, 256] | None = None,
                     description: app_commands.Range[str, 1, 100] | None = None, private: bool = False) -> None:
        gid = interaction.guild_id or 0
        lang = await self.bot.db.get_language(gid)
        old = await cc.get(self.bot.db, gid, name.strip().lstrip("/").lower().replace(" ", "-")) or {}
        try:
            saved = await cc.save(self.bot, gid, name, {**old, "text": answer.replace("\\n", "\n"), "embed": embed or bool(title), "title": title or old.get("title", ""), "description": description or old.get("description", ""), "private": private})
            text = TEXT(lang, "saved", name=saved) + "\n-# " + TEXT(lang, "vars", v=" ".join(f"`{v}`" for v in cc.VARIABLES))
        except cc.CustomError as exc:
            text = "❌ " + translate(str(exc), lang)
        with literal():
            await interaction.response.send_message(text, ephemeral=True)

    @command.command(name="delete", description="Delete one of the server's commands.")
    @app_commands.describe(name="Which command?")
    @app_commands.autocomplete(name=names)
    async def delete(self, interaction: discord.Interaction, name: str) -> None:
        lang, name = await self.bot.db.get_language(interaction.guild_id), name.strip().lstrip("/").lower()
        done = await cc.remove(self.bot, interaction.guild_id or 0, name)
        with literal():
            await interaction.response.send_message(TEXT(lang, "gone", name=name) if done else "❌ " + TEXT(lang, "none"), ephemeral=True)

    @command.command(name="list", description="All commands of this server.")
    async def show(self, interaction: discord.Interaction) -> None:
        gid = interaction.guild_id or 0
        lang, rows = await self.bot.db.get_language(gid), await cc.items(self.bot.db, gid)
        card = discord.Embed(title=TEXT(lang, "title"), color=Config.COLOR_PRIMARY, description="\n".join(f"{'▫️' if r['enabled'] else '⏸️'} `/{r['name']}` - {TEXT(lang, 'row', n=r['uses'])}" for r in rows)[:4000] or TEXT(lang, "empty"))
        card.set_footer(text=TEXT(lang, "foot", a=len(rows), b=await cc.limit(self.bot, gid)))
        with literal():
            await interaction.response.send_message(embed=card, ephemeral=True)


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(CustomCommandsCog(bot))
