"""
Virtual server economy system with wallet/bank, daily claims, work shifts,
server shop with purchasable items/roles, inventories, and admin currency adjustments.
"""

from __future__ import annotations

import random
import time
import discord
from discord import app_commands
from discord.ext import commands

from bot.core.bot import CommunityBot
from bot.services import economy as eco, extras, shop
from bot.core.reply_language import literal
from bot.core.utils import create_embed, error_embed, format_duration, success_embed


class EconomyCog(commands.Cog, name="Gazdaság"):
    """Játékbeli virtuális szerverpontok és bolt rendszer."""

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot

    async def _get_account(self, guild_id: int, user_id: int) -> dict:
        """Fetch user balance or initialize empty account."""
        row = await self.bot.db.fetch_one(
            "SELECT * FROM economy WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )
        if not row:
            await self.bot.db.execute(
                "INSERT OR IGNORE INTO economy (guild_id, user_id) VALUES (?, ?)",
                (guild_id, user_id),
            )
            row = await self.bot.db.fetch_one(
                "SELECT * FROM economy WHERE guild_id = ? AND user_id = ?",
                (guild_id, user_id),
            )
        return row or {"wallet": 0, "bank": 0, "last_daily": 0, "last_work": 0}

    # =========================================================================
    # USER COMMANDS
    # =========================================================================

    @app_commands.command(name="balance", description="Egyenleg megtekintése (Pénztárca és Bank).")
    @app_commands.describe(member="A tag, akinek az egyenlegét meg szeretnéd nézni")
    async def balance(
        self, interaction: discord.Interaction, member: discord.User | None = None
    ) -> None:
        target = member or interaction.user
        if interaction.guild_id is None:
            return

        acc = await self._get_account(interaction.guild_id, target.id)
        wallet = acc.get("wallet", 0)
        bank = acc.get("bank", 0)
        total = wallet + bank

        embed = create_embed(
            title=f"💰 {target.display_name} Egyenlege",
            color=0x2ECC71,
            author=target,
        )
        embed.add_field(name="Pénztárca", value=f"🪙 **{wallet:,}** pont", inline=True)
        embed.add_field(name="Bank", value=f"🏦 **{bank:,}** pont", inline=True)
        embed.add_field(name="Összesen", value=f"💎 **{total:,}** pont", inline=True)

        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="daily", description="Napi pontjutalom begyűjtése (24 óránként egyszer).")
    async def daily(self, interaction: discord.Interaction) -> None:
        if interaction.guild_id is None:
            return

        acc = await self._get_account(interaction.guild_id, interaction.user.id)
        now = time.time()
        last_daily = acc.get("last_daily", 0)
        cooldown = 86400  # 24 hours

        if now - last_daily < cooldown:
            remaining = int(cooldown - (now - last_daily))
            await interaction.response.send_message(
                embed=error_embed(
                    "Türelmet Kérünk",
                    f"A mai jutalmadat már átvetted! Gyere vissza: **{format_duration(remaining)}** múlva.",
                ),
                ephemeral=True,
            )
            return

        rules = await extras.load(self.bot.db, interaction.guild_id)
        async with eco.change(self.bot.db, interaction.guild_id, interaction.user.id) as data:
            days = eco.streak(data)
        bonus = eco.streak_bonus(days)
        reward = eco.roll(*sorted((int(rules["eco_daily_min"]), int(rules["eco_daily_max"])))) + bonus
        await self.bot.db.execute(
            "UPDATE economy SET wallet = wallet + ?, last_daily = ? WHERE guild_id = ? AND user_id = ? AND last_daily = ?",
            (reward, now, interaction.guild_id, interaction.user.id, last_daily),
        )
        await eco.progress(self.bot.db, interaction.guild_id, interaction.user.id, "daily")

        await interaction.response.send_message(
            embed=success_embed(
                "Napi Jutalom Átvéve! 🎉",
                f"Sikeresen jóváírtunk a pénztárcádban **{reward}** pontot! Gyere vissza holnap is!"
                + (f"\n🔥 {days} napja egymás után: +{bonus} pont" if bonus else ""),
            )
        )

    @app_commands.command(name="work", description="Dolgozz egy műszakot a szerveren pontokért (1 órás cooldown).")
    async def work(self, interaction: discord.Interaction) -> None:
        if interaction.guild_id is None:
            return

        acc = await self._get_account(interaction.guild_id, interaction.user.id)
        now = time.time()
        last_work = acc.get("last_work", 0)
        cooldown = 3600  # 1 hour

        if now - last_work < cooldown:
            remaining = int(cooldown - (now - last_work))
            await interaction.response.send_message(
                embed=error_embed(
                    "Fáradt Vagy Még",
                    f"Nemrég fejezted be a műszakodat! Pihenj még: **{format_duration(remaining)}**.",
                ),
                ephemeral=True,
            )
            return

        jobs = [
            "Kiszállítottad a pizzákat a városban", "Kijavítottál egy szerver hibát", "Segítettél új tagoknak eligazodni",
            "Megírtál egy hasznos bot modult", "Rendbe raktad a közösségi csatornákat",
        ]
        rules = await extras.load(self.bot.db, interaction.guild_id)
        desc, wage = random.choice(jobs), eco.roll(*sorted((int(rules["eco_work_min"]), int(rules["eco_work_max"]))))

        await self.bot.db.execute(
            "UPDATE economy SET wallet = wallet + ?, last_work = ? WHERE guild_id = ? AND user_id = ?",
            (wage, now, interaction.guild_id, interaction.user.id),
        )

        await eco.progress(self.bot.db, interaction.guild_id, interaction.user.id, "work")
        await interaction.response.send_message(
            embed=success_embed("Munka Elvégezve 💼", f"{desc}, és kerestél **{wage}** pontot!")
        )

    @app_commands.command(name="pay", description="Pont átutalása egy másik szervertagnak.")
    @app_commands.describe(member="A kedvezményezett tag", amount="Átutalandó összeg")
    async def pay(
        self, interaction: discord.Interaction, member: discord.User, amount: int
    ) -> None:
        if interaction.guild_id is None:
            return

        if member.id == interaction.user.id:
            await interaction.response.send_message("Nem utalhatsz saját magadnak!", ephemeral=True)
            return
        if member.bot:
            await interaction.response.send_message("Botoknak nem utalhatsz pontot!", ephemeral=True)
            return
        if amount <= 0:
            await interaction.response.send_message("Pozitív összeget adj meg!", ephemeral=True)
            return

        if not await self.bot.db.spend(interaction.guild_id, interaction.user.id, amount):
            await interaction.response.send_message(
                embed=error_embed("Nincs Elég Pontod", "Nincs ennyi pont a készpénzes pénztárcádban!"),
                ephemeral=True,
            )
            return

        await self.bot.db.credit(interaction.guild_id, member.id, amount)

        await interaction.response.send_message(
            embed=success_embed(
                "Sikeres Átutalás 💸",
                f"{interaction.user.mention} átutalt **{amount:,}** pontot neki: {member.mention}!",
            )
        )

    # =========================================================================
    # SHOP & INVENTORY
    # =========================================================================

    @app_commands.command(name="shop", description="A szerver boltjában megvásárolható tárgyak és rangok.")
    async def shop(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            return

        items = await self.bot.db.fetch_all(
            "SELECT * FROM shop_items WHERE guild_id = ? AND active = 1 ORDER BY price ASC",
            (interaction.guild.id,),
        )
        if not items:
            await interaction.response.send_message(
                embed=error_embed("Üres Bolt", "Ebben a boltban még nincsenek eladó tárgyak!"),
                ephemeral=True,
            )
            return

        lines = []
        for it in items:
            left = f" • 📦 {it['stock']}" if it["stock"] >= 0 else ""
            role_txt = f" (Rang: <@&{it['role_id']}>)" if it["role_id"] else ""
            lines.append(
                f"**ID: #{it['id']}** - **{it['name']}** • 🪙 `{it['price']:,}` pont{left}{role_txt}\n"
                f"*{it['description'] or 'Nincs leírás'}*\n"
            )

        embed = create_embed(
            title=f"🛒 {interaction.guild.name} • Bolt",
            description="\n".join(lines)[:4000],
            color=0x5865F2,
            footer="Vásárláshoz használd: /eco buy <item_id>",
        )
        await interaction.response.send_message(embed=embed)

    async def shop_names(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[int]]:
        rows = await shop.items(self.bot.db, interaction.guild_id or 0)
        return [app_commands.Choice(name=f"{r['name']} - {r['price']:,}"[:100], value=r["id"]) for r in rows if r["active"] and current.lower() in f"{r['id']} {r['name']}".lower()][:25]

    @app_commands.command(name="buy", description="Tárgy megvásárlása a szerver boltjából.")
    @app_commands.describe(item_id="A megvásárolni kívánt tárgy azonosítója (ID)")
    @app_commands.autocomplete(item_id=shop_names)
    async def buy(self, interaction: discord.Interaction, item_id: int) -> None:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return

        result, item = await shop.buy(self.bot.db, interaction.guild.id, interaction.user.id, item_id)
        if result == "poor":
            await interaction.response.send_message(
                embed=error_embed("Nincs Elég Pontod", f"Ez a tárgy **{item['price']:,}** pontba kerül."),
                ephemeral=True,
            )
            return
        if result != "ok":
            await interaction.response.send_message({"missing": "❌ Nem található ilyen termék a boltban!", "stock": "❌ Ez a termék elfogyott.", "limit": "❌ Ebből már nem vehetsz többet."}[result], ephemeral=True)
            return

        # Grant role if associated
        granted_role_msg = ""
        if item["role_id"]:
            role = interaction.guild.get_role(item["role_id"])
            if shop.role_problem(interaction.guild, role) is None:
                try:
                    await interaction.user.add_roles(role, reason="Bolt vásárlás")
                    granted_role_msg = f"\nKaptál egy új szerepkört is: {role.mention}!"
                except Exception:
                    pass

        await interaction.response.send_message(
            embed=success_embed(
                "Sikeres Vásárlás! 🎉",
                f"Sikeresen megvásároltad ezt: **{item['name']}**!{granted_role_msg}",
            )
        )

    @app_commands.command(name="inventory", description="Saját megvásárolt tárgyaid megtekintése.")
    async def inventory(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            return

        rows = await self.bot.db.fetch_all(
            """
            SELECT i.quantity, i.bought_at, s.name, s.description
            FROM inventories i
            JOIN shop_items s ON i.item_id = s.id
            WHERE i.guild_id = ? AND i.user_id = ?
            ORDER BY i.bought_at DESC
            """,
            (interaction.guild.id, interaction.user.id),
        )
        if not rows:
            await interaction.response.send_message("A táskád még üres!", ephemeral=True)
            return

        lines = [f"• **{r['name']}** - *{r['description'] or 'Nincs leírás'}*" for r in rows]
        embed = create_embed(
            title=f"🎒 {interaction.user.display_name} Eszköztára",
            description="\n".join(lines),
            color=0x3498DB,
        )
        await interaction.response.send_message(embed=embed)

    # =========================================================================
    # ADMIN ECONOMY COMMANDS
    # =========================================================================

    economy_admin = app_commands.Group(
        name="economy",
        description="Egyenlegek és bolt kezelése",
        default_permissions=discord.Permissions(administrator=True),
    )

    @economy_admin.command(name="addmoney", description="Pont jóváírása egy tag egyenlegén.")
    async def money_add(self, interaction: discord.Interaction, member: discord.Member, amount: int) -> None:
        if not interaction.guild or amount <= 0:
            return
        await self.bot.db.execute(
            """
            INSERT INTO economy (guild_id, user_id, wallet) VALUES (?, ?, ?)
            ON CONFLICT(guild_id, user_id) DO UPDATE SET wallet = wallet + ?
            """,
            (interaction.guild.id, member.id, amount, amount),
        )
        await interaction.response.send_message(
            embed=success_embed("Sikeres", f"**{amount:,}** pont hozzáadva neki: {member.mention}")
        )

    @economy_admin.command(name="additem", description="Új termék felvitele a boltba.")
    @app_commands.describe(
        name="A termék neve",
        price="Ár pontokban",
        role="Jutalom rang (opcionális)",
        description="Rövid leírás a termékről",
    )
    async def shop_add(
        self,
        interaction: discord.Interaction,
        name: str,
        price: int,
        role: discord.Role | None = None,
        description: str = "",
    ) -> None:
        if not interaction.guild or price <= 0:
            await interaction.response.send_message("Érvénytelen paraméterek!", ephemeral=True)
            return

        try:
            item_id = await shop.save(self.bot.db, interaction.guild, {"name": name, "price": price, "role_id": str(role.id) if role else "", "description": description})
        except shop.ShopError as exc:
            await interaction.response.send_message(f"❌ {exc}", ephemeral=True)
            return
        await interaction.response.send_message(
            embed=success_embed("Bolt Termék Létrehozva", f"**{name}** (#ID: {item_id}) sikeresen elérhető a boltban!")
        )

    @economy_admin.command(name="removeitem", description="Take an item out of the shop.")
    @app_commands.describe(item="The item")
    async def shop_remove(self, interaction: discord.Interaction, item: int) -> None:
        have = any(r["id"] == item for r in await shop.items(self.bot.db, interaction.guild_id))
        if have:
            await shop.remove(self.bot.db, interaction.guild_id, item)
        texts = ("✅ The item is gone.", "✅ A termék kikerült a boltból.", "✅ Der Artikel ist entfernt.", "✅ 商品を削除しました。") if have else ("❌ There is no such item.", "❌ Nincs ilyen termék.", "❌ Diesen Artikel gibt es nicht.", "❌ その商品はありません。")
        with literal():
            await interaction.response.send_message(texts[{"hu": 1, "de": 2, "ja": 3}.get(await self.bot.db.get_language(interaction.guild_id), 0)], ephemeral=True)

    @shop_remove.autocomplete("item")
    async def _remove_names(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[int]]:
        return await self.shop_names(interaction, current)


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(EconomyCog(bot))
