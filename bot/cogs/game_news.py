"""Game notifications: free games, discounts and seasonal sales from Epic, Steam and GOG.

/alerts games channel  - choose the channel (and optional ping role)
/alerts games settings - what to post: kinds, stores, smallest discount, how often
/alerts games now      - look at the current free games, discounts or sales
/alerts games check    - check right away and post anything new
/alerts games disable  - stop posting

Free games and sales are posted one by one, discounts as one list a day (or week).
"""
from __future__ import annotations

import asyncio
import json
import logging
import time

import discord
from discord import app_commands
from discord.ext import commands, tasks

from bot.core.bot import CommunityBot
from bot.core.features import running
from bot.core.reply_language import literal
from bot.core.utils import error_embed, info_embed, success_embed
from bot.services import extras
from bot.services.game_deals import KINDS, STORES, Deal, DealSource, pick
from config import DATA_DIR

logger = logging.getLogger("bot.gamenews")

CHECK_MINUTES = 30
COLORS = {"epic": 0x2A2A2A, "steam": 0x1B6FB5, "gog": 0x8A2BE2}
CUSTOM_EVENTS = DATA_DIR / "sale_calendar.json"   # added by the owner in the admin panel
MAX_PER_ROUND = 6   # a freshly set up server gets the rest half an hour later instead of a wall of posts

TEXT = {
    "en": {"free": "Free to keep", "upcoming": "Free soon", "loot": "Free in-game loot", "event": "Sale", "until": "Ends {t}", "from": "Free from {t}",
           "price": "~~{old}~~ → **Free!**", "gratis": "**Free!**", "get": "Get it on {store}", "open": "Open {store}", "deals": "🏷️ Today's best discounts",
           "deals_week": "🏷️ This week's best discounts", "rating": "👍 {n}%", "none": "Nothing here right now.", "usd": "Prices in US dollars",
           "event_line": "Started {a}, ends {b}."},
    "hu": {"free": "Ingyen megtartható", "upcoming": "Hamarosan ingyenes", "loot": "Ingyenes játékon belüli tárgy", "event": "Leárazás", "until": "Eddig szerezhető meg: {t}",
           "from": "Ekkortól ingyenes: {t}", "price": "~~{old}~~ → **Ingyenes!**", "gratis": "**Ingyenes!**", "get": "Megszerzem ({store})", "open": "{store} megnyitása",
           "deals": "🏷️ A mai legjobb akciók", "deals_week": "🏷️ A hét legjobb akciói", "rating": "👍 {n}%", "none": "Most nincs itt semmi.",
           "usd": "Az árak dollárban", "event_line": "Kezdete: {a}, vége: {b}."},
    "de": {"free": "Gratis zum Behalten", "upcoming": "Bald gratis", "loot": "Gratis Ingame-Inhalte", "event": "Sale", "until": "Endet {t}", "from": "Gratis ab {t}",
           "price": "~~{old}~~ → **Kostenlos!**", "gratis": "**Kostenlos!**", "get": "Bei {store} holen", "open": "{store} öffnen", "deals": "🏷️ Die besten Angebote heute",
           "deals_week": "🏷️ Die besten Angebote der Woche", "rating": "👍 {n} %", "none": "Gerade nichts dabei.", "usd": "Preise in US-Dollar",
           "event_line": "Beginn: {a}, Ende: {b}."},
    "ja": {"free": "無料配布中", "upcoming": "まもなく無料", "loot": "無料のゲーム内アイテム", "event": "セール", "until": "終了：{t}", "from": "無料開始：{t}",
           "price": "~~{old}~~ → **無料！**", "gratis": "**無料！**", "get": "{store} で入手", "open": "{store} を開く", "deals": "🏷️ 今日のおすすめ割引",
           "deals_week": "🏷️ 今週のおすすめ割引", "rating": "👍 {n}%", "none": "今は何もありません。", "usd": "価格は米ドル", "event_line": "開始：{a}、終了：{b}"},
}


class DestinationError(ValueError):
    """The configured channel is unavailable or cannot receive posts."""


def words(lang: str) -> dict[str, str]:
    return TEXT.get(lang, TEXT["en"])


def deal_embed(deal: Deal, lang: str = "en") -> discord.Embed:
    w = words(lang)
    icon = {"free": "🎁", "upcoming": "🟡", "loot": "🎒", "event": "🎉"}.get(deal.kind, "🏷️")
    embed = discord.Embed(title=deal.title[:256], url=deal.url, color=COLORS.get(deal.store, 0x5865F2))
    embed.set_author(name=f"{icon} {STORES.get(deal.store, deal.store)} · {w.get(deal.kind, '')}")
    lines = []
    if deal.kind == "event":
        if deal.start and deal.end:
            lines.append(w["event_line"].format(a=discord.utils.format_dt(deal.start, "D"), b=discord.utils.format_dt(deal.end, "R")))
    else:
        lines.append(w["price"].format(old=deal.old_price) if deal.old_price else w["gratis"])
        if deal.kind == "upcoming" and deal.start:
            lines.append(w["from"].format(t=f"{discord.utils.format_dt(deal.start, 'f')} ({discord.utils.format_dt(deal.start, 'R')})"))
        elif deal.end:
            lines.append(w["until"].format(t=f"{discord.utils.format_dt(deal.end, 'f')} ({discord.utils.format_dt(deal.end, 'R')})"))
    if deal.text:
        lines += ["", deal.text if len(deal.text) <= 300 else deal.text[:297] + "…"]
    embed.description = "\n".join(lines)
    if deal.image:
        embed.set_image(url=deal.image)
    embed.set_footer(text=deal.source)
    return embed


def discounts_embed(deals: list[Deal], lang: str = "en", weekly: bool = False) -> discord.Embed:
    w = words(lang)
    lines = []
    for d in deals:
        rating = f" · {w['rating'].format(n=d.rating)}" if d.rating else ""
        title = discord.utils.escape_markdown(d.title[:80]).replace("[", "(").replace("]", ")")
        lines.append(f"**-{d.percent}%** [{title}]({d.url})\n-# {STORES.get(d.store, d.store)} · ~~{d.old_price}~~ → **{d.new_price}**{rating}")
    embed = discord.Embed(title=w["deals_week" if weekly else "deals"], description="\n".join(lines)[:4096] or w["none"], color=0x2ECC71)
    if deals and deals[0].image:
        embed.set_thumbnail(url=deals[0].image)
    embed.set_footer(text=f"CheapShark · {w['usd']}")
    return embed


def deal_view(deal: Deal, lang: str = "en") -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    label = words(lang)["open" if deal.kind in ("event", "upcoming") else "get"].format(store=STORES.get(deal.store, deal.store))
    view.add_item(discord.ui.Button(label=label[:80], url=deal.url))
    if deal.source == "GamerPower":
        view.add_item(discord.ui.Button(label="GamerPower", url="https://www.gamerpower.com/"))
    return view


async def custom_events() -> list[dict]:
    try:
        rows = json.loads(CUSTOM_EVENTS.read_text("utf-8"))
        return rows if isinstance(rows, list) else []
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        logger.warning("A saját akciónaptár nem olvasható: %s", CUSTOM_EVENTS)
        return []


class GameNewsCog(commands.Cog, name="Game Notifications"):
    """Ingyenes játékok, akciók és leárazások automatikus kiírása."""

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot
        self.source = DealSource(lambda: getattr(bot, "session", None), custom_events)
        # The scheduled task, /alerts games check and /alerts games now share this lock, so nothing is posted twice.
        self._guild_locks: dict[int, asyncio.Lock] = {}

    async def cog_load(self) -> None:
        if not self.check_loop.is_running():
            self.check_loop.start()

    async def cog_unload(self) -> None:
        self.check_loop.cancel()

    async def _destination(self, guild: discord.Guild, channel_id: int) -> discord.TextChannel:
        channel = guild.get_channel(int(channel_id))
        if channel is None:
            try:
                channel = await guild.fetch_channel(int(channel_id))
            except discord.NotFound as exc:
                raise DestinationError("A beállított csatorna már nem létezik.") from exc
            except discord.HTTPException as exc:
                raise DestinationError("A bot nem fér hozzá a beállított csatornához.") from exc
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != guild.id:
            raise DestinationError("A beállított cél nem ennek a szervernek a szöveges csatornája.")
        me = guild.me
        if me is None:
            raise DestinationError("A bot szervertagsága nem érhető el; próbáld újra később.")
        perms = channel.permissions_for(me)
        missing = [text for flag, text in (("view_channel", "Csatorna megtekintése"), ("send_messages", "Üzenetküldés"),
                                           ("embed_links", "Linkek beágyazása")) if not getattr(perms, flag, False)]
        if missing:
            raise DestinationError("Hiányzó botjogosultság a célcsatornában: " + ", ".join(missing))
        return channel

    async def post_new_games(self, guild_id: int) -> int:
        """Post everything new this server asked for. Returns the number of games and sales posted."""
        async with self._guild_locks.setdefault(int(guild_id), asyncio.Lock()):
            db = self.bot.db
            settings = await db.get_epic_settings(guild_id)
            guild = self.bot.get_guild(guild_id)
            if not settings or guild is None:
                return 0
            try:
                channel = await self._destination(guild, settings["channel_id"])
            except DestinationError as exc:
                logger.warning("A játék értesítők csatornája nem használható (guild=%s): %s", guild_id, exc)
                return 0
            cfg = await extras.load(db, guild_id)
            kinds, stores = set(extras.words(cfg["gamenews_kinds"])), set(extras.words(cfg["gamenews_stores"]))
            if not settings.get("include_upcoming"):
                kinds.discard("upcoming")
            now = int(time.time())
            weekly = cfg["gamenews_digest"] == "weekly"
            # One hour of tolerance keeps a daily list from drifting later every day.
            digest_due = now - int(cfg["gamenews_last_digest"] or 0) >= (7 * 86400 if weekly else 86400) - 3600
            if not digest_due:
                kinds.discard("discount")
            if not kinds or not stores:
                return 0
            lang = await db.get_language(guild_id, channel.id)
            posted = await db.epic_posted_keys(guild_id)
            fresh = pick(await self.source.get(kinds), kinds=kinds, stores=stores, min_discount=int(cfg["gamenews_min_discount"]),
                         min_rating=int(cfg["gamenews_min_rating"]), posted=posted)
            role = guild.get_role(int(settings["role_id"])) if settings.get("role_id") else None
            single = [d for d in fresh if d.kind != "discount"][:MAX_PER_ROUND]
            discounts = [d for d in fresh if d.kind == "discount"][:int(cfg["gamenews_max"])]
            sent: list[str] = []
            mentions = discord.AllowedMentions(everyone=False, users=False, roles=[role] if role else False)
            try:
                with literal():   # already in the server's language
                    for i, deal in enumerate(single):
                        # One ping per round is enough, and never for something that is only coming.
                        ping = role.mention if role is not None and i == 0 and deal.kind != "upcoming" else None
                        await channel.send(content=ping, embed=deal_embed(deal, lang), view=deal_view(deal, lang), allowed_mentions=mentions)
                        sent.append(deal.key)
                    if discounts:
                        await channel.send(content=role.mention if role is not None and not single else None,
                                           embed=discounts_embed(discounts, lang, weekly), allowed_mentions=mentions)
                        sent += [d.key for d in discounts]
                        await db.update_extras(guild_id, gamenews_last_digest=now)
            except discord.HTTPException as exc:
                logger.warning("Játék értesítő kiírása sikertelen (guild=%s, channel=%s): %s", guild_id, channel.id, type(exc).__name__)
            if sent:
                await db.mark_epic_posted(guild_id, sent, now)
            return len(sent)

    @tasks.loop(minutes=CHECK_MINUTES)
    async def check_loop(self) -> None:
        for config in await self.bot.db.list_epic_settings():
            if not running(self.bot, "gamenews"):
                continue
            try:
                await self.post_new_games(config["guild_id"])
            except Exception:
                logger.exception("Játék értesítő hiba (guild %s)", config["guild_id"])

    @check_loop.before_loop
    async def _before_check(self) -> None:
        try:
            await self.bot.wait_until_ready()
        except RuntimeError:
            pass

    gamenews = app_commands.Group(name="gamenews", description="Ingyenes játékok, akciók és leárazások", guild_only=True)

    @staticmethod
    async def _denied(interaction: discord.Interaction) -> bool:
        if interaction.permissions.manage_guild or interaction.permissions.administrator:
            return False
        await interaction.response.send_message(embed=error_embed(
            "Nincs jogosultság", "Ehhez Szerver kezelése jogosultság szükséges."), ephemeral=True)
        return True

    @gamenews.command(name="channel", description="Csatorna beállítása a játék értesítőknek.")
    @app_commands.describe(channel="Ide kerülnek az értesítések", role="Ezt a rangot pingeli (opcionális)")
    async def news_channel(self, interaction: discord.Interaction, channel: discord.TextChannel, role: discord.Role | None = None) -> None:
        if await self._denied(interaction):
            return
        try:
            await self._destination(interaction.guild, channel.id)
        except DestinationError as exc:
            await interaction.response.send_message(embed=error_embed("Nem használható csatorna", str(exc)), ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        await self.bot.db.set_epic_settings(interaction.guild.id, channel.id, role.id if role else None, True)
        count = await self.post_new_games(interaction.guild.id)
        await interaction.followup.send(embed=success_embed(
            "Játék értesítők beállítva",
            f"Az értesítések ide kerülnek: {channel.mention}\n" + (f"Ping: {role.mention}\n" if role else "")
            + f"Most kiírva: **{count}**\nHogy mit írjon ki, azt a `/alerts games settings` paranccsal állíthatod."), ephemeral=True)

    @gamenews.command(name="settings", description="Mit írjon ki: ingyenes játékok, akciók, leárazások.")
    @app_commands.describe(discounts="Akciós lista kiírása", sales="Nagy leárazások (pl. téli vásár)", loot="Játékon belüli ajándékok",
                           min_discount="Legkisebb kedvezmény százalékban", frequency="Milyen gyakran jöjjön az akciós lista",
                           store="Csak ebből a boltból")
    @app_commands.choices(frequency=[app_commands.Choice(name="Naponta", value="daily"), app_commands.Choice(name="Hetente", value="weekly")],
                          store=[app_commands.Choice(name="Minden bolt", value="all"), *(app_commands.Choice(name=n, value=k) for k, n in STORES.items())])
    async def news_settings(self, interaction: discord.Interaction, discounts: bool | None = None, sales: bool | None = None, loot: bool | None = None,
                            min_discount: app_commands.Range[int, 10, 95] | None = None, frequency: app_commands.Choice[str] | None = None,
                            store: app_commands.Choice[str] | None = None) -> None:
        if await self._denied(interaction):
            return
        cfg = await extras.load(self.bot.db, interaction.guild.id)
        kinds = set(extras.words(cfg["gamenews_kinds"]))
        for kind, value in (("discount", discounts), ("event", sales), ("loot", loot)):
            if value is not None:
                (kinds.add if value else kinds.discard)(kind)
        updates: dict = {"gamenews_kinds": json.dumps([k for k in KINDS if k in kinds])}
        if min_discount is not None:
            updates["gamenews_min_discount"] = int(min_discount)
        if frequency is not None:
            updates["gamenews_digest"] = frequency.value
        if store is not None:
            updates["gamenews_stores"] = json.dumps(list(STORES) if store.value == "all" else [store.value])
        await self.bot.db.update_extras(interaction.guild.id, **updates)
        cfg.update(updates)
        yes = lambda k: "✅" if k in kinds else "❌"  # noqa: E731
        shown = ", ".join(STORES[s] for s in extras.words(cfg["gamenews_stores"]) if s in STORES)
        ready = await self.bot.db.get_epic_settings(interaction.guild.id)
        await interaction.response.send_message(embed=info_embed(
            "Játék értesítők",
            f"{yes('free')} Ingyenes játékok\n{yes('upcoming')} Hamarosan ingyenes játékok\n{yes('loot')} Játékon belüli ajándékok\n"
            f"{yes('discount')} Akciók\n{yes('event')} Nagy leárazások\n\n"
            f"Boltok: **{shown}**\nLegkisebb kedvezmény: **{cfg['gamenews_min_discount']}%**"
            + ("" if ready else "\n\n⚠️ Még nincs csatorna beállítva: `/alerts games channel`")), ephemeral=True)

    @gamenews.command(name="disable", description="A játék értesítők kikapcsolása.")
    async def news_disable(self, interaction: discord.Interaction) -> None:
        if await self._denied(interaction):
            return
        removed = await self.bot.db.delete_epic_settings(interaction.guild.id)
        await interaction.response.send_message(embed=success_embed("Kikapcsolva", "A játék értesítők kikapcsolva.") if removed
                                                else info_embed("Nincs beállítva", "A játék értesítők nem voltak bekapcsolva."), ephemeral=True)

    @gamenews.command(name="check", description="Azonnali ellenőrzés: kiírja, ami új.")
    async def news_check(self, interaction: discord.Interaction) -> None:
        if await self._denied(interaction):
            return
        if not await self.bot.db.get_epic_settings(interaction.guild.id):
            await interaction.response.send_message(embed=error_embed(
                "Nincs beállítva", "Előbb állíts be csatornát: `/alerts games channel`"), ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        count = await self.post_new_games(interaction.guild.id)
        await interaction.followup.send(embed=info_embed(
            "Ellenőrzés kész", f"Most kiírva: **{count}**" if count else "Most nincs semmi új."), ephemeral=True)

    @gamenews.command(name="now", description="A mostani ingyenes játékok, akciók vagy leárazások.")
    @app_commands.describe(show="Mit mutasson")
    @app_commands.choices(show=[app_commands.Choice(name="Ingyenes játékok", value="free"), app_commands.Choice(name="Akciók", value="discount"),
                                app_commands.Choice(name="Nagy leárazások", value="event")])
    async def news_now(self, interaction: discord.Interaction, show: app_commands.Choice[str] | None = None) -> None:
        await interaction.response.defer()
        kind = show.value if show else "free"
        kinds = {"free", "upcoming", "loot"} if kind == "free" else {kind}
        cfg = await extras.load(self.bot.db, interaction.guild.id)
        lang = await self.bot.db.get_language(interaction.guild.id)
        deals = pick(await self.source.get(kinds), kinds=kinds, stores=set(STORES), min_discount=int(cfg["gamenews_min_discount"]),
                     min_rating=int(cfg["gamenews_min_rating"]))
        if not deals:
            down = {"free": "epic", "discount": "discounts"}.get(kind) in self.source.errors
            await interaction.followup.send(embed=error_embed("Hiba", "A boltok listája most nem érhető el, próbáld újra később.") if down
                                            else info_embed("Játék értesítők", "Most nincs itt semmi."))
            return
        with literal():
            if kind == "discount":
                await interaction.followup.send(embed=discounts_embed(deals[:10], lang))
            else:
                await interaction.followup.send(embeds=[deal_embed(d, lang) for d in deals[:6]])


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(GameNewsCog(bot))
