"""Server boost notifications with Discord Components v2, Embed, or Plain text."""
import aiohttp
import discord
from bot.core.i18n_languages import BOOST_MESSAGES

async def send_boost_message(
    bot: discord.Client,
    guild: discord.Guild,
    member: discord.Member,
    channel_id: int,
    *,
    lang: str = "en",
    mode: str = "components_v2",
    emoji: str = "💜",
    accent_color: int = 16023551,
):
    tpl = BOOST_MESSAGES.get(lang, BOOST_MESSAGES["en"])
    count = guild.premium_subscription_count or 1
    level = guild.premium_tier
    title = tpl["title"]
    body = tpl["body"].format(user=member.mention, emoji=emoji)
    footer = tpl["footer"].format(count=count, level=level)

    channel = guild.get_channel(channel_id)
    if channel is None:
        return

    if mode == "plain":
        await channel.send(f"{title}\n{body}\n{footer}")
        return

    if mode == "embed":
        embed = discord.Embed(title=title.lstrip("# ").strip(), description=body, color=accent_color)
        embed.set_thumbnail(url=member.display_avatar.url)
        embed.set_footer(text=footer.lstrip("-# ").strip())
        await channel.send(embed=embed)
        return

    payload = {
        "flags": 32768,
        "components": [{
            "type": 17,
            "accent_color": accent_color,
            "spoiler": False,
            "components": [{
                "type": 9,
                "accessory": {
                    "type": 11,
                    "media": {"url": member.display_avatar.url},
                    "spoiler": False,
                },
                "components": [
                    {"type": 10, "content": title},
                    {"type": 10, "content": body},
                    {"type": 10, "content": footer},
                ],
            }],
        }],
    }
    url = f"https://discord.com/api/v10/channels/{channel.id}/messages"
    headers = {"Authorization": f"Bot {bot.http.token}", "Content-Type": "application/json"}
    async with aiohttp.ClientSession() as session:
        await session.post(url, json=payload, headers=headers)
