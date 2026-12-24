"""
Premium status (/premium) the web dashboard (/dashboard). The owner gives Premium with /owner premium or in the admin panel.
The dashboard web server lives and dies with this cog.
"""

from __future__ import annotations

import logging

from typing import Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from bot.core.bot import CommunityBot
from bot.core.reply_language import literal, translate
from bot.core.texts import speaker
try:
    from bot.services import payments
except ImportError:   # the free edition
    payments = None  # type: ignore[assignment]
from bot.services.app_icons import icon
from bot.core.utils import create_embed, error_embed
from bot.dashboard.server import Dashboard, premium_perks, login_url
from bot.services.premium_look import PremiumLook
from config import Config

logger = logging.getLogger("bot.premium")

PREMIUM_COLOR = 0xF5B841


def perks(lang: str, bot: Any = None) -> str:
    """One line per perk in the server's language. Goes into the description: a field holds only 1024 characters."""
    free = {"hu": "ingyen", "de": "kostenlos", "ja": "無料"}.get(lang, "free")
    return "\n".join(f"{icon(p['pic'])} **{translate(p['title'], lang, True)}** - {translate(p['premium'], lang, True)}"
                     + ("" if p["free"] == "-" else f" *({free}: {translate(p['free'], lang, True)})*") for p in premium_perks(bot))


SHOP = speaker({
    "month": ("{price} a month", "{price} havonta", "{price} im Monat", "月額 {price}"), "year": ("{price} a year", "{price} évente", "{price} im Jahr", "年額 {price}"), "lifetime": ("{price} once, forever", "{price} egyszer, örökre", "{price} einmalig, für immer", "{price} 買い切り"),
    "pay": ("Continue on Stripe's payment page. Premium starts as soon as the payment arrives. This link is only for you.", "Folytasd a Stripe fizetési oldalán. A Premium azonnal elindul, amint a fizetés megérkezik. Ez a link csak neked szól.",
            "Weiter geht es auf der Zahlungsseite von Stripe. Premium startet, sobald die Zahlung da ist. Dieser Link ist nur für dich.", "Stripe の支払いページに進んでください。支払い完了後すぐに Premium が始まります。このリンクはあなた専用です。"),
    "open": ("Go to payment", "Tovább a fizetéshez", "Zur Zahlung", "支払いへ進む"), "later": ("❌ Payments aren't available right now. Try again later.", "❌ A fizetés most nem érhető el. Próbáld újra később.", "❌ Zahlungen sind gerade nicht möglich. Versuche es später noch einmal.", "❌ 現在お支払いはご利用いただけません。あとでもう一度お試しください。"),
    "have": ("❌ This server already has a running subscription.", "❌ Ennek a szervernek már van élő előfizetése.", "❌ Dieser Server hat schon ein laufendes Abo.", "❌ このサーバーにはすでに有効なサブスクリプションがあります。"),
    "ask": ("Get Premium", "Premium kérése", "Premium anfragen", "Premium について問い合わせる"),
})


def money(amount: int, currency: str) -> str:
    """Stripe counts in the smallest unit; a few currencies have none."""
    value = amount if currency in {"JPY", "KRW", "VND", "CLP", "ISK"} else amount / 100
    return f"{value:,.0f} {currency}" if float(value).is_integer() else f"{value:,.2f} {currency}"


class BuyView(discord.ui.View):
    """One button for each plan. Everybody may pay for the server; the payment link is made on the click."""

    def __init__(self, bot: CommunityBot, lang: str, plans: list[dict[str, Any]]) -> None:
        super().__init__(timeout=900)
        self.bot, self.lang = bot, lang
        for plan in plans:
            button: discord.ui.Button = discord.ui.Button(label=SHOP(lang, plan["plan"], price=money(plan["amount"], plan["currency"])), style=discord.ButtonStyle.primary)
            button.callback = self._buy(plan["plan"])  # type: ignore[method-assign]
            self.add_item(button)
        if not plans and Config.SUPPORT_URL.startswith("https://"):
            self.add_item(discord.ui.Button(label=SHOP(lang, "ask"), url=Config.SUPPORT_URL))

    def _buy(self, plan: str) -> Any:
        async def press(interaction: discord.Interaction) -> None:
            await interaction.response.defer(ephemeral=True, thinking=True)
            view, gid = None, interaction.guild_id or 0
            rows = await self.bot.db.fetch_all("SELECT status FROM stripe_payments WHERE guild_id = ?", (gid,))
            if any(r["status"] in payments.ACTIVE or r["status"] == "paid" for r in rows):
                text = SHOP(self.lang, "have")
            else:
                try:
                    url = await payments.checkout(self.bot.session, self.bot.db, gid, interaction.user.id, plan)
                    text, view = SHOP(self.lang, "pay"), discord.ui.View()
                    view.add_item(discord.ui.Button(label=SHOP(self.lang, "open"), url=url))
                except payments.PaymentError as exc:
                    logger.warning("Fizetés indítása sikertelen (guild=%d): %s", gid, exc)
                    text = SHOP(self.lang, "later")
            with literal():
                await interaction.followup.send(text, ephemeral=True, **({"view": view} if view else {}))
        return press


class PremiumCog(commands.Cog, name="Premium"):
    """Premium előfizetések kezelése és a web dashboard."""

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot
        self.dashboard = Dashboard(bot)
        self.look = self.dashboard.look = PremiumLook(bot, self.dashboard._fetch_image)

    async def cog_load(self) -> None:
        self.bot.db.on_premium_change = self.look.changed
        self.watch.start()
        if not Config.DASHBOARD_ENABLED:
            return
        try:
            await self.dashboard.start()
        except OSError as exc:  # port busy etc. - the bot must still run
            logger.error("A web dashboard nem indult el (%s:%d): %s",
                         Config.DASHBOARD_HOST, Config.DASHBOARD_PORT, exc)

    async def cog_unload(self) -> None:
        self.watch.cancel()
        self.bot.db.on_premium_change = None
        await self.dashboard.stop()

    @tasks.loop(minutes=5)
    async def watch(self) -> None:
        """Premium can simply run out: then nobody calls a command, so the bot looks itself."""
        await self.look.sweep()

    @watch.before_loop
    async def _before_watch(self) -> None:
        try:
            await self.bot.wait_until_ready()
        except RuntimeError:
            self.watch.cancel()

    # ------------------------------------------------------------------ dashboard
    @app_commands.command(name="dashboard", description="Belépő link a Vantiq web dashboardhoz.")
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.guild_only()
    async def dashboard_cmd(self, interaction: discord.Interaction) -> None:
        language = await self.bot.db.get_language(interaction.guild_id) if interaction.guild_id else "en"
        if not Config.DASHBOARD_ENABLED:
            title, desc = (("Dashboard kikapcsolva", "A web dashboard nincs engedélyezve.")
                           if language == "hu" else ("Dashboard disabled", "The web dashboard is not enabled."))
            await interaction.response.send_message(embed=error_embed(title, desc), ephemeral=True)
            return
        if language == "hu":
            description = (f"**Dashboard:** {Config.DASHBOARD_URL}\n"
                           "Jelentkezz be a fiókoddal a szervereid kezeléséhez.\n\n"
                           f"**[Biztonságos gyors belépés]({login_url(interaction.user.id)})** "
                           "(10 percig érvényes, ne oszd meg!)")
        else:
            description = (f"**Dashboard:** {Config.DASHBOARD_URL}\n"
                           "Sign in to manage your servers.\n\n"
                           f"**[Quick sign-in link]({login_url(interaction.user.id)})** "
                           "(expires in 10 minutes - do not share it!)")
        embed = create_embed(title="🖥️ Vantiq Dashboard", description=description,
                             color=Config.COLOR_PRIMARY)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    # ------------------------------------------------------------------ onboarding
    @commands.Cog.listener()
    async def on_guild_join(self, guild: discord.Guild) -> None:
        """Welcome message in the first channel the bot may write to."""
        me = guild.me
        candidates = [guild.system_channel, *sorted(guild.text_channels, key=lambda c: c.position)]
        channel = next((c for c in candidates
                        if c and c.permissions_for(me).send_messages and c.permissions_for(me).embed_links), None)
        if channel is None:
            return
        # The server defaults to English; honor an existing explicit /language setting.
        language = await self.bot.db.get_language(guild.id)
        if language == "hu":
            welcome_title = "👋 Köszi, hogy hozzáadtál!"
            welcome_desc = (
                f"A **Vantiq** mostantól aktív a(z) **{guild.name}** szerveren.\n\n"
                "**⚠️ Első lépés - szerepkörök**\n"
                "> A **Szerver beállítások → Rangok** alatt helyezd a bot rangját "
                "a kezelendő rangok fölé.\n\n"
                "**⚙️ Beállítás:** Használd a **Dashboard** gombot vagy a `/setup` parancsot.\n"
                "**🌐 Nyelv:** `/language` (English / magyar)"
            )
        else:
            welcome_title = "👋 Thanks for adding Vantiq!"
            welcome_desc = (
                f"**Vantiq** is now active on **{guild.name}**!\n\n"
                "**⚠️ First step - role hierarchy**\n"
                "> In **Server Settings → Roles**, move the Vantiq role above the "
                "roles it needs to manage.\n\n"
                "**⚙️ Setup:** Click **Dashboard** below, or use `/setup` "
                "to configure server features.\n"
                "**🌐 Language:** `/language` (English / magyar)"
            )
        embed = create_embed(title=welcome_title, description=welcome_desc, color=Config.COLOR_PRIMARY)
        if self.bot.user:
            embed.set_thumbnail(url=self.bot.user.display_avatar.url)
        embed.set_footer(text=f"Vantiq • {Config.DASHBOARD_URL}")
        view = discord.ui.View()
        view.add_item(discord.ui.Button(label="Dashboard", emoji="🖥️", url=Config.DASHBOARD_URL))
        if Config.SUPPORT_URL:
            view.add_item(discord.ui.Button(label="Support", emoji="💬", url=Config.SUPPORT_URL))
        try:
            await channel.send(embed=embed, view=view)
        except discord.HTTPException as exc:
            logger.warning("Üdvözlő üzenet nem küldhető (guild=%d): %s", guild.id, exc)

    # ------------------------------------------------------------------ premium
    @app_commands.command(name="premium", description="A szerver Premium státusza és előnyei.")
    @app_commands.guild_only()
    async def premium_status(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        lang = await self.bot.db.get_language(interaction.guild.id)
        row = await self.bot.db.get_premium(interaction.guild.id)
        if row:
            desc = f"✅ Ez a szerver **Premium**!\nLejár: <t:{row['expires_at']}:F> (<t:{row['expires_at']}:R>)"
        else:
            desc = "❌ Ez a szerver még nem Premium."
        await interaction.response.defer(ephemeral=True)
        view = BuyView(self.bot, lang, [] if row else await payments.plans(self.bot.session))
        embed = create_embed(title="Vantiq Premium", description=f"{translate(desc, lang)}\n\n{perks(lang, self.bot)}", color=PREMIUM_COLOR)
        with literal():
            await interaction.followup.send(embed=embed, ephemeral=True, **({"view": view} if view.children else {}))


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(PremiumCog(bot))
    if Config.FREE_EDITION:
        bot.tree.remove_command("premium")
