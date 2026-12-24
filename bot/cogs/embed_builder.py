"""
/embed - create a custom embed message in any channel.

Slash options are single-line, so ``\\n`` in a text option becomes a line break.
"""

from __future__ import annotations

import re

import discord
from discord import app_commands
from discord.ext import commands

from bot.core.reply_language import literal
from bot.core.bot import CommunityBot
from bot.core.utils import error_embed, success_embed

NAMED_COLORS = {
    "piros": 0xE74C3C, "red": 0xE74C3C,
    "zold": 0x2ECC71, "zöld": 0x2ECC71, "green": 0x2ECC71,
    "kek": 0x3498DB, "kék": 0x3498DB, "blue": 0x3498DB,
    "sarga": 0xF1C40F, "sárga": 0xF1C40F, "yellow": 0xF1C40F,
    "lila": 0x9B59B6, "purple": 0x9B59B6,
    "narancs": 0xE67E22, "orange": 0xE67E22,
    "feher": 0xFFFFFF, "fehér": 0xFFFFFF, "white": 0xFFFFFF,
    "fekete": 0x111111, "black": 0x111111,
    "szurke": 0x95A5A6, "szürke": 0x95A5A6, "gray": 0x95A5A6, "grey": 0x95A5A6,
    "blurple": 0x5865F2,
}
HEX_RE = re.compile(r"^#?(?:0x)?([0-9a-fA-F]{6}|[0-9a-fA-F]{3})$")


def parse_color(value: str | None) -> int | None:
    """Parse '#ff0000', 'ff0000', '0xff0000', 'f00' or a colour name. Returns None if invalid."""
    if not value:
        return 0x5865F2
    value = value.strip().lower()
    if value in NAMED_COLORS:
        return NAMED_COLORS[value]
    match = HEX_RE.match(value)
    if not match:
        return None
    digits = match.group(1)
    if len(digits) == 3:
        digits = "".join(c * 2 for c in digits)
    return int(digits, 16)


def multiline(text: str | None) -> str | None:
    return text.replace("\\n", "\n") if text else text


def valid_url(url: str | None) -> bool:
    return url is None or url.startswith(("http://", "https://"))


class EmbedBuilderCog(commands.Cog, name="Embed"):
    """Egyedi embed üzenetek készítése."""

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot

    @app_commands.command(name="embed", description="Egyedi embed üzenet létrehozása (\\n = új sor).")
    @app_commands.describe(
        title="Cím",
        description="Szöveg - új sorhoz írd: \\n",
        channel="Melyik csatornába (alapból ide)",
        color="Szín: #5865F2, ff0000 vagy név (piros, zöld, kék, sárga, lila...)",
        image="Nagy kép URL",
        thumbnail="Kis kép (jobb felső sarok) URL",
        footer="Lábléc szöveg",
        url="A cím linkje",
        content="Embed feletti sima szöveg (pl. @említés)",
        author="Írja ki a szerzőt (téged) az embed tetején",
        timestamp="Időbélyeg az embed alján",
    )
    @app_commands.default_permissions(manage_messages=True)
    @app_commands.guild_only()
    async def embed(
        self,
        interaction: discord.Interaction,
        title: app_commands.Range[str, 1, 256] | None = None,
        description: app_commands.Range[str, 1, 4000] | None = None,
        channel: discord.TextChannel | None = None,
        color: str | None = None,
        image: str | None = None,
        thumbnail: str | None = None,
        footer: app_commands.Range[str, 1, 2048] | None = None,
        url: str | None = None,
        content: app_commands.Range[str, 1, 2000] | None = None,
        author: bool = False,
        timestamp: bool = False,
    ) -> None:
        if not title and not description and not image:
            await interaction.response.send_message(embed=error_embed(
                "Üres embed", "Adj meg legalább címet, leírást vagy képet!"), ephemeral=True)
            return
        parsed_color = parse_color(color)
        if parsed_color is None:
            await interaction.response.send_message(embed=error_embed(
                "Érvénytelen szín", "Használj hex kódot (pl. `#5865F2`) vagy színnevet (piros, zöld, kék...)."), ephemeral=True)
            return
        if not all(valid_url(u) for u in (image, thumbnail, url)):
            await interaction.response.send_message(embed=error_embed(
                "Érvénytelen link", "A kép és link mezőknek `https://` címmel kell kezdődniük."), ephemeral=True)
            return

        target = channel or interaction.channel
        if not isinstance(target, (discord.TextChannel, discord.Thread, discord.VoiceChannel)):
            await interaction.response.send_message(embed=error_embed("Hiba", "Ebbe a csatornába nem tudok írni."), ephemeral=True)
            return
        member = interaction.user
        if channel is not None and isinstance(member, discord.Member) and not channel.permissions_for(member).send_messages:
            await interaction.response.send_message(embed=error_embed(
                "Nincs jogod", f"Nincs üzenetküldési jogod itt: {channel.mention}"), ephemeral=True)
            return

        embed = discord.Embed(
            title=multiline(title),
            description=multiline(description),
            color=parsed_color,
            url=url,
            timestamp=discord.utils.utcnow() if timestamp else None,
        )
        if image:
            embed.set_image(url=image)
        if thumbnail:
            embed.set_thumbnail(url=thumbnail)
        if footer:
            embed.set_footer(text=multiline(footer))
        if author:
            embed.set_author(name=member.display_name, icon_url=member.display_avatar.url)

        await interaction.response.defer(ephemeral=True)
        try:
            message = await target.send(content=multiline(content), embed=embed)
        except discord.HTTPException as exc:
            await interaction.followup.send(embed=error_embed("Sikertelen küldés", f"`{exc.text or exc}`"), ephemeral=True)
            return
        await interaction.followup.send(embed=success_embed(
            "Embed elküldve", f"[Ugrás az üzenethez]({message.jump_url}) • {target.mention}"), ephemeral=True)


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(EmbedBuilderCog(bot))
