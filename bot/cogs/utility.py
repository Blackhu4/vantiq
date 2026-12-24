"""
Utility, information, diagnostic, and privacy commands.
"""

from __future__ import annotations

import datetime
import io
import json
import time
import discord
from discord import app_commands
from discord.ext import commands

from bot.core.everywhere import account_url
from bot.core.bot import CommunityBot
from bot.core.reply_language import literal
from bot.core.texts import speaker
from bot.core.utils import create_embed, format_duration, ping_ms
from bot.services.webdata import WebError, get_json
from config import Config

INVITE = speaker({
    "account": ("Add to my account", "Hozzáadás a fiókomhoz", "Zu meinem Konto hinzufügen", "自分のアカウントに追加"),
    "account_text": ("Games, fun and tools in every server, group chat and private message.", "Játékok, szórakozás és eszközök minden szerveren, csoportban és privát beszélgetésben.",
                     "Spiele, Spaß und Werkzeuge auf jedem Server, in Gruppen und in Privatnachrichten.", "ゲームや便利ツールを、どのサーバー、グループ、DMでも使えます。"),
    "user": ("❌ That's a member, not a bot.", "❌ Ez egy tag, nem bot.", "❌ Das ist ein Mitglied, kein Bot.", "❌ それはボットではなくメンバーです。"),
    "private": ("🔒 **{name}** isn't public: only its owner can add it to servers.", "🔒 **{name}** nem nyilvános: csak a tulajdonosa adhatja hozzá szerverekhez.", "🔒 **{name}** ist nicht öffentlich: Nur der Besitzer kann ihn hinzufügen.",
                "🔒 **{name}** は公開されていないため、所有者しか追加できません。"),
    "link": ("**{name}** is public, you can add it to your server.", "**{name}** nyilvános, hozzáadhatod a szerveredhez.", "**{name}** ist öffentlich, du kannst ihn zu deinem Server hinzufügen.", "**{name}** は公開されています。サーバーに追加できます。"),
    "maybe": ("This is the usual invite link of **{name}**. I couldn't check whether the bot is public.", "Ez **{name}** szokásos meghívó linkje. Azt nem tudtam ellenőrizni, hogy nyilvános-e.", "Das ist der übliche Einladungslink von **{name}**. Ob der Bot öffentlich ist, konnte ich nicht prüfen.",
              "**{name}** の一般的な招待リンクです。公開されているかは確認できませんでした。"),
    "button": ("Add to server", "Hozzáadás szerverhez", "Zum Server hinzufügen", "サーバーに追加"),
})


class UtilityCog(commands.Cog, name="Segédeszközök"):
    """Hasznos lekérdezések, szerver és felhasználói információk, GDPR adatkezelés."""

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot

    @app_commands.command(name="ping", description="Bot válaszidejének (Latency) ellenőrzése.")
    async def ping(self, interaction: discord.Interaction) -> None:
        start_time = time.perf_counter()
        await interaction.response.defer()
        end_time = time.perf_counter()

        api_latency = round((end_time - start_time) * 1000)
        ws = ping_ms(self.bot)
        ws_latency = "-" if ws is None else ws

        embed = create_embed(
            title="🏓 Pong!",
            color=Config.COLOR_SUCCESS,
        )
        embed.add_field(name="WebSocket Késleltetés", value=f"`{ws_latency} ms`", inline=True)
        embed.add_field(name="API Válaszidő", value=f"`{api_latency} ms`", inline=True)
        await interaction.followup.send(embed=embed)

    @app_commands.command(name="avatar", description="Egy felhasználó profilképének megjelenítése.")
    @app_commands.describe(member="A tag (opcionális, alapértelmezett: te magad)")
    async def avatar(
        self, interaction: discord.Interaction, member: discord.User | None = None
    ) -> None:
        # discord.User (not Member): the option also resolves when the instance sends no
        # resolved member object, which made the old Member-typed option fail silently.
        await interaction.response.defer()
        target = member or interaction.user
        if interaction.guild and not isinstance(target, discord.Member):
            target = interaction.guild.get_member(target.id) or target

        asset = target.display_avatar
        static = asset.with_static_format("png") if not asset.is_animated() else asset
        ext = "gif" if asset.is_animated() else "png"
        embed = create_embed(
            title=f"🖼️ {target.display_name} profilképe",
            color=Config.COLOR_PRIMARY,
        )
        embed.description = f"[PNG]({static.with_size(1024).url})" + (
            f" • [GIF]({asset.with_size(1024).url})" if asset.is_animated() else ""
        )

        # Upload the image itself: an embed that only links to the CDN shows a broken
        # image when the instance's media proxy can't fetch it (seen on Dawgcord).
        file: discord.File | None = None
        try:
            data = await (asset if asset.is_animated() else static).with_size(1024).read()
            file = discord.File(io.BytesIO(data), filename=f"avatar.{ext}")
            embed.set_image(url=f"attachment://avatar.{ext}")
        except Exception:
            embed.set_image(url=static.with_size(1024).url)

        if file is not None:
            await interaction.followup.send(embed=embed, file=file)
        else:
            await interaction.followup.send(embed=embed)

    @app_commands.command(name="userinfo", description="Részletes adatok egy felhasználóról.")
    @app_commands.describe(member="A megtekintendő tag")
    async def userinfo(
        self, interaction: discord.Interaction, member: discord.User | None = None
    ) -> None:
        target = member or interaction.user
        here = isinstance(target, discord.Member)   # everywhere else only the account is known
        roles = [r.mention for r in reversed(target.roles[1:])] if here else []
        roles_text = ", ".join(roles[:10]) if roles else "Nincsenek különleges rangok"
        if len(roles) > 10:
            roles_text += f" (+ további {len(roles) - 10} rang)"

        embed = create_embed(
            title=f"👤 {target.display_name} adatai",
            thumbnail=target.display_avatar.url,
            author=target,
            color=target.color.value or Config.COLOR_PRIMARY,
        )
        embed.add_field(name="Felhasználónév", value=f"`{target}`", inline=True)
        embed.add_field(name="Azonosító (ID)", value=f"`{target.id}`", inline=True)
        embed.add_field(name="Bot fiók?", value="Igen 🤖" if target.bot else "Nem 👤", inline=True)
        embed.add_field(name="Fiók Létrehozva", value=f"<t:{int(target.created_at.timestamp())}:D> (<t:{int(target.created_at.timestamp())}:R>)", inline=False)
        if here and target.joined_at:
            embed.add_field(name="Szerverre Csatlakozott", value=f"<t:{int(target.joined_at.timestamp())}:D> (<t:{int(target.joined_at.timestamp())}:R>)", inline=False)
        if here:
            embed.add_field(name="Rangok", value=roles_text, inline=False)

        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="serverinfo", description="Részletes információk az aktuális Discord szerverről.")
    async def serverinfo(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if not guild:
            return

        total_members = guild.member_count or 0
        text_channels = len(guild.text_channels)
        voice_channels = len(guild.voice_channels)
        categories = len(guild.categories)
        role_count = len(guild.roles)

        embed = create_embed(
            title=f"🏰 {guild.name} • Szerver Információk",
            thumbnail=guild.icon.url if guild.icon else None,
            color=Config.COLOR_PRIMARY,
        )
        embed.add_field(name="Tulajdonos", value=f"<@{guild.owner_id}>", inline=True)
        embed.add_field(name="Szerver ID", value=f"`{guild.id}`", inline=True)
        embed.add_field(name="Létrehozva", value=f"<t:{int(guild.created_at.timestamp())}:D>", inline=True)
        embed.add_field(name="Tagok száma", value=f"👥 **{total_members}** fő", inline=True)
        embed.add_field(name="Rangok száma", value=f"🎭 **{role_count}** rang", inline=True)
        embed.add_field(name="Csatornák", value=f"💬 {text_channels} szöveges | 🔊 {voice_channels} hang | 📁 {categories} kategória", inline=False)

        await interaction.response.send_message(embed=embed)

    async def _other_bot(self, interaction: discord.Interaction, bot: discord.User) -> None:
        """Invite link of any public bot. Discord only tells whether it is public when it is asked directly."""
        lang = await self.bot.db.get_language(interaction.guild_id)
        if not bot.bot:
            await interaction.response.send_message(INVITE(lang, "user"), ephemeral=True)
            return
        await interaction.response.defer()
        try:
            info = await get_json(self.bot.session, f"{Config.DISCORD_API_BASE or 'https://discord.com/api/v10'}/applications/{bot.id}/rpc", keep=300)
        except WebError:   # very old bots have another application ID
            info = {}
        view = None
        if info.get("bot_public") is False:
            text = INVITE(lang, "private", name=bot.name)
        else:
            text = INVITE(lang, "link" if info else "maybe", name=bot.name)
            view = discord.ui.View()
            view.add_item(discord.ui.Button(label=INVITE(lang, "button"), url=f"{Config.DISCORD_WEB_BASE}/oauth2/authorize?client_id={info.get('id') or bot.id}&scope=bot%20applications.commands"))
        card = discord.Embed(title=f"🤖 {bot.name}", description=text + (f"\n\n{str(info['description'])[:600]}" if info.get("description") else ""), color=Config.COLOR_PRIMARY)
        card.set_thumbnail(url=bot.display_avatar.url)
        with literal():
            await interaction.followup.send(embed=card, **({"view": view} if view else {}))

    @app_commands.command(name="invite", description="A bot hivatalos meghívó linkje a szerveredre.")
    @app_commands.describe(bot="Another bot: a bot of this server or its ID (empty = this bot)")
    async def invite(self, interaction: discord.Interaction, bot: discord.User | None = None) -> None:
        if bot is not None and (self.bot.user is None or bot.id != self.bot.user.id):
            await self._other_bot(interaction, bot)
            return
        client_id = self.bot.user.id if self.bot.user else "CLIENT_ID"
        # Administrator / standard management permissions
        perms = "8"
        link = f"{Config.DISCORD_WEB_BASE}/oauth2/authorize?client_id={client_id}&permissions={perms}&scope=bot%20applications.commands"

        embed = create_embed(
            title="🔗 Hívd meg a botot a saját szerveredre!",
            description=f"[Kattints ide a bot meghívásához!]({link})",
            color=Config.COLOR_PRIMARY,
        )
        view = discord.ui.View()
        if Config.USER_INSTALL and self.bot.user:
            lang = await self.bot.db.get_language(interaction.guild_id)
            embed.add_field(name=INVITE(lang, "account"), value=INVITE(lang, "account_text"), inline=False)
            view.add_item(discord.ui.Button(label=INVITE(lang, "account"), url=account_url(self.bot.user.id)))
        await interaction.response.send_message(embed=embed, ephemeral=True, **({"view": view} if view.children else {}))

    # =========================================================================
    # GDPR & PRIVACY
    # =========================================================================

    @app_commands.command(name="mydata", description="Megmutatja, letölti vagy törli a rólad tárolt adatokat.")
    async def mydata(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        embed = await self.data_embed(interaction)
        view = MyDataView(self, interaction.user.id)
        view.message = await interaction.followup.send(embed=embed, view=view, ephemeral=True, wait=True)

    async def data_embed(self, interaction: discord.Interaction) -> discord.Embed:
        data = await self.bot.db.get_user_data_summary(interaction.user.id)
        guilds: dict[int, list[str]] = {}

        def add(rows: list[dict], line) -> None:
            for row in rows:
                guilds.setdefault(int(row["guild_id"]), []).append(line(row))

        add(data["levels"], lambda r: f"⭐ {r['level']}. szint ({r['xp']} XP)")
        add([r for r in data["economy"] if r["wallet"] + r["bank"]], lambda r: f"🪙 {r['wallet'] + r['bank']} érme")
        add(data["activity"], lambda r: f"💬 {r['message_count']} üzenet, {format_duration(int(r['voice_seconds'] or 0))} hangcsatornában")
        add(data["birthdays"], lambda r: f"🎂 {r['month']:02d}. {r['day']:02d}.")
        embed = create_embed(
            title="🔒 A rólad tárolt adatok",
            description="Ezt csak te látod. Az üzeneteid szövegét nem tároljuk.",
            color=Config.COLOR_INFO, thumbnail=interaction.user.display_avatar.url,
        )
        here = interaction.guild_id
        for gid in sorted(guilds, key=lambda g: (g != here, g))[:8]:
            guild = self.bot.get_guild(gid)
            name = discord.utils.escape_markdown(guild.name) if guild else f"{gid}" if gid else "Szervereken kívül"
            embed.add_field(name=("📍 " if gid == here else "") + name[:200], value="\n".join(guilds[gid])[:1024], inline=False)
        if len(guilds) > 8:
            embed.add_field(name="További szerverek", value=f"+{len(guilds) - 8} - a letöltött fájlban mind benne van.", inline=False)
        if not guilds:
            embed.add_field(name="Szerverek", value="Nincs rólad szerverhez kötött adat.", inline=False)
        embed.add_field(name="Emlékeztetők", value=f"{data['reminders_count']}", inline=True)
        embed.add_field(name="Moderáció", inline=True, value=(
            f"Figyelmeztetések: {data['warnings_count']}\nEsetek: {data['mod_cases_count']}\nTicketek: {data['tickets_count']}"))
        embed.set_footer(text="A moderációs adatokat a szerverek kezelik, azokat a törlés nem érinti.")
        return embed

    @app_commands.command(name="deletedata", description="A rólad tárolt személyes adatok törlése.")
    async def deletedata(self, interaction: discord.Interaction) -> None:
        await self.ask_delete(interaction)

    async def ask_delete(self, interaction: discord.Interaction) -> None:
        from bot.views.confirmation_views import ConfirmationView

        view = ConfirmationView(author_id=interaction.user.id)
        await interaction.response.send_message(
            "⚠️ **Biztosan törlöd a személyes adataidat minden szerveren?** Elvész a szinted, az érméid, a játékaid, a statisztikád, "
            "a születésnapod, az emlékeztetőid és az összekötött fiókjaid. Ez nem vonható vissza!",
            view=view, ephemeral=True)
        await view.wait()
        if view.value:
            await self.bot.db.delete_user_personal_data(interaction.user.id)
        await interaction.edit_original_response(
            content="✅ A személyes adataidat töröltük." if view.value else "Törlés megszakítva.", view=None)


class MyDataView(discord.ui.View):
    """Buttons under /mydata: download everything, delete everything."""

    def __init__(self, cog: UtilityCog, user_id: int) -> None:
        super().__init__(timeout=600)
        self.cog, self.user_id, self.message = cog, user_id, None

    async def on_timeout(self) -> None:
        if self.message is not None:
            try:
                await self.message.edit(view=None)
            except discord.HTTPException:
                pass

    @discord.ui.button(label="Letöltés", emoji="📥", style=discord.ButtonStyle.primary)
    async def download(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        data = await self.cog.bot.db.export_user_data(self.user_id)
        raw = json.dumps({"user_id": str(self.user_id), "exported_at": discord.utils.utcnow().isoformat(timespec="seconds"), "data": data},
                         ensure_ascii=False, indent=2).encode()
        await interaction.followup.send("Itt van minden, amit rólad tárolunk (JSON, bármilyen szövegszerkesztővel megnyitható).",
                                        file=discord.File(io.BytesIO(raw), filename=f"vantiq-{self.user_id}.json"), ephemeral=True)

    @discord.ui.button(label="Minden adatom törlése", emoji="🗑️", style=discord.ButtonStyle.danger)
    async def delete(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.cog.ask_delete(interaction)


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(UtilityCog(bot))
