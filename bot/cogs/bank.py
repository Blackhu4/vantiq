"""Bank, rewards, quests, pranks and businesses: the part of /eco that keeps a server playing."""
from __future__ import annotations

import time
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from bot.core.bot import CommunityBot
from bot.core.reply_language import literal
from bot.core.texts import speaker
from bot.services import economy as eco
from bot.services import extras
from config import Config

TEXT = speaker({
    "bank": ("Your bank", "A bankod", "Deine Bank", "あなたの銀行"),
    "balance": ("In the wallet: **{wallet:,}** 🪙\nIn the bank: **{bank:,}** of {space:,} 🪙\nNobody can prank you out of coins that are in the bank.", "A pénztárcádban: **{wallet:,}** 🪙\nA bankban: **{bank:,}** / {space:,} 🪙\nA bankban lévő érmét senki sem csenheti el.",
                "In der Geldbörse: **{wallet:,}** 🪙\nAuf der Bank: **{bank:,}** von {space:,} 🪙\nMünzen auf der Bank sind vor Streichen sicher.", "財布：**{wallet:,}** 🪙\n銀行：**{bank:,}** / {space:,} 🪙\n銀行のコインはいたずらされません。"),
    "next": ("A bigger account ({space:,} 🪙) costs **{price:,}** 🪙: `/eco bank upgrade`", "Egy nagyobb számla ({space:,} 🪙) ára **{price:,}** 🪙: `/eco bank upgrade`", "Ein größeres Konto ({space:,} 🪙) kostet **{price:,}** 🪙: `/eco bank upgrade`",
             "口座の拡張（{space:,} 🪙）は **{price:,}** 🪙：`/eco bank upgrade`"),
    "in": ("You put **{n:,}** 🪙 into the bank.", "**{n:,}** 🪙 került a bankba.", "**{n:,}** 🪙 sind jetzt auf der Bank.", "**{n:,}** 🪙 を預けました。"),
    "out": ("You took **{n:,}** 🪙 out of the bank.", "**{n:,}** 🪙 kivéve a bankból.", "**{n:,}** 🪙 abgehoben.", "**{n:,}** 🪙 を引き出しました。"),
    "bigger": ("Your account now holds up to **{space:,}** 🪙.", "A számládon mostantól **{space:,}** 🪙 fér el.", "Dein Konto fasst jetzt bis zu **{space:,}** 🪙.", "口座の上限が **{space:,}** 🪙 になりました。"),
    "largest": ("Your account can't get any bigger.", "A számlád már nem lehet nagyobb.", "Dein Konto ist schon so groß wie möglich.", "口座はこれ以上拡張できません。"),
    "full": ("Your account is full. `/eco bank upgrade` makes it bigger.", "A számlád tele van. Az `/eco bank upgrade` megnöveli.", "Dein Konto ist voll. `/eco bank upgrade` macht es größer.", "口座がいっぱいです。`/eco bank upgrade` で拡張できます。"),
    "poor": ("You don't have enough: this needs **{n:,}** 🪙.", "Nincs elég pénzed: ehhez **{n:,}** 🪙 kell.", "Dafür reicht es nicht: Du brauchst **{n:,}** 🪙.", "お金が足りません：**{n:,}** 🪙 必要です。"),
    "nothing": ("There is nothing to move.", "Nincs mit átrakni.", "Es gibt nichts zu bewegen.", "動かせるお金がありません。"),
    "amount": ("Write a number, or `all`.", "Írj egy számot, vagy azt, hogy `all`.", "Schreibe eine Zahl oder `all`.", "数字または `all` を入力してください。"),
    "wait": ("You can do this again <t:{at}:R>.", "Ezt legközelebb ekkor teheted meg: <t:{at}:R>.", "Das geht wieder <t:{at}:R>.", "次に使えるのは <t:{at}:R> です。"),
    "weekly": ("Your weekly reward: **{n:,}** 🪙", "A heti jutalmad: **{n:,}** 🪙", "Deine Wochenbelohnung: **{n:,}** 🪙", "ウィークリー報酬：**{n:,}** 🪙"),
    "monthly": ("Your monthly reward: **{n:,}** 🪙", "A havi jutalmad: **{n:,}** 🪙", "Deine Monatsbelohnung: **{n:,}** 🪙", "マンスリー報酬：**{n:,}** 🪙"),
    "busk_yes": ("People liked your song. You got **{n}** 🪙.", "Tetszett a dalod az embereknek. Kaptál **{n}** 🪙-t.", "Dein Lied hat den Leuten gefallen. Du bekommst **{n}** 🪙.", "演奏が好評で **{n}** 🪙 もらいました。"),
    "busk_no": ("It rained and nobody stopped to listen.", "Esett az eső, senki sem állt meg meghallgatni.", "Es hat geregnet und niemand blieb stehen.", "雨が降って誰も立ち止まりませんでした。"),
    "prank_off": ("Pranks are switched off on this server.", "A csínytevés ki van kapcsolva ezen a szerveren.", "Streiche sind auf diesem Server ausgeschaltet.", "このサーバーではいたずらは無効です。"),
    "prank_self": ("Pick another member, not yourself or a bot.", "Egy másik tagot válassz, ne magadat vagy egy botot.", "Wähle ein anderes Mitglied, nicht dich selbst oder einen Bot.", "自分やボット以外のメンバーを選んでください。"),
    "prank_poor": ("You need at least **{n}** 🪙 in your wallet for a prank.", "Legalább **{n}** 🪙 kell a pénztárcádba egy csínyhez.", "Für einen Streich brauchst du mindestens **{n}** 🪙 in der Geldbörse.", "いたずらには財布に最低 **{n}** 🪙 必要です。"),
    "prank_empty": ("{who} has too few coins in the wallet. That would be no fun.", "{who} pénztárcájában túl kevés érme van. Úgy nem vicces.", "{who} hat zu wenige Münzen in der Geldbörse. Das wäre nicht lustig.", "{who} の財布にはほとんどコインがありません。"),
    "prank_guard": ("Somebody pranked {who} not long ago. Pick somebody else.", "{who} nemrég már áldozat volt. Válassz mást.", "{who} wurde gerade erst hereingelegt. Such dir jemand anderen.", "{who} は最近いたずらされたばかりです。別の人を選びましょう。"),
    "prank_yes": ("The prank worked: {who} handed you **{n:,}** 🪙 laughing.", "Bejött a csíny: {who} nevetve átadott **{n:,}** 🪙-t.", "Der Streich hat geklappt: {who} gab dir lachend **{n:,}** 🪙.", "いたずら成功！{who} が笑いながら **{n:,}** 🪙 くれました。"),
    "prank_no": ("{who} saw it coming. You owe them an ice cream: **{n:,}** 🪙.", "{who} átlátott rajtad. Jössz neki egy fagyival: **{n:,}** 🪙.", "{who} hat dich durchschaut. Du schuldest ein Eis: **{n:,}** 🪙.", "{who} にバレました。お詫びのアイス代：**{n:,}** 🪙"),
    "cooldowns": ("When can you do it again?", "Mikor csinálhatod újra?", "Wann geht es wieder?", "次に使える時間"),
    "ready": ("ready", "kész", "bereit", "使えます"),
    "quests": ("Today's quests", "A mai küldetések", "Heutige Aufgaben", "今日のクエスト"),
    "q_work": ("Work {n} times", "Dolgozz {n} alkalommal", "Arbeite {n}-mal", "{n} 回働く"), "q_arcade": ("Play {n} games with /eco games", "Játssz {n} játékot: /eco games", "Spiele {n} Spiele mit /eco games", "/eco games で {n} 回遊ぶ"),
    "q_explore": ("Explore the forest {n} times", "Fedezd fel az erdőt {n} alkalommal", "Erkunde den Wald {n}-mal", "森を {n} 回探索する"), "q_daily": ("Take your daily reward", "Vedd át a napi jutalmad", "Hole deine Tagesbelohnung", "デイリー報酬を受け取る"),
    "q_games": ("Win {n} games with /game", "Nyerj {n} játékot: /game", "Gewinne {n} Spiele mit /game", "/game で {n} 回勝つ"), "q_bank": ("Put money into the bank", "Tegyél pénzt a bankba", "Zahle Geld auf die Bank ein", "銀行に預ける"),
    "q_paid": ("You received **{n:,}** 🪙 for finished quests.", "**{n:,}** 🪙 jóváírva a kész küldetésekért.", "Du hast **{n:,}** 🪙 für erledigte Aufgaben bekommen.", "クエスト達成で **{n:,}** 🪙 を獲得しました。"),
    "q_foot": ("New quests every day. Finished ones are paid when you open this list.", "Minden nap új küldetések. A készek árát ennek a listának a megnyitásakor kapod meg.", "Jeden Tag neue Aufgaben. Erledigte werden beim Öffnen dieser Liste ausgezahlt.", "毎日更新。達成分はこの一覧を開くと支払われます。"),
    "shops": ("Businesses", "Vállalkozások", "Unternehmen", "ビジネス"),
    "b_row": ("**{income:,}** 🪙 an hour · price {price:,} 🪙", "óránként **{income:,}** 🪙 · ára {price:,} 🪙", "**{income:,}** 🪙 pro Stunde · Preis {price:,} 🪙", "1時間に **{income:,}** 🪙・価格 {price:,} 🪙"),
    "b_own": ("level {level} · **{income:,}** 🪙 an hour · waiting: **{store:,}** 🪙", "{level}. szint · óránként **{income:,}** 🪙 · vár rád: **{store:,}** 🪙", "Stufe {level} · **{income:,}** 🪙 pro Stunde · bereit: **{store:,}** 🪙",
              "レベル {level}・1時間に **{income:,}** 🪙・受取待ち **{store:,}** 🪙"),
    "b_foot": ("They keep up to 24 hours of income. Collect it with /eco business collect.", "Legfeljebb 24 órányi bevételt gyűjtenek. Vedd át: /eco business collect.", "Sie sammeln bis zu 24 Stunden Einnahmen. Hole sie mit /eco business collect.", "最大24時間分たまります。/eco business collect で受け取れます。"),
    "b_new": ("**{name}** is yours.", "**{name}** a tiéd.", "**{name}** gehört jetzt dir.", "**{name}** を手に入れました。"),
    "b_up": ("**{name}** is now level {level}.", "**{name}** mostantól {level}. szintű.", "**{name}** ist jetzt Stufe {level}.", "**{name}** がレベル {level} になりました。"),
    "b_top": ("**{name}** already has the highest level.", "**{name}** már a legmagasabb szinten van.", "**{name}** hat schon die höchste Stufe.", "**{name}** はすでに最大レベルです。"),
    "b_none": ("You don't own this business.", "Ez a vállalkozás nem a tiéd.", "Dieses Unternehmen gehört dir nicht.", "このビジネスは所有していません。"),
    "b_empty": ("You don't own a business yet. `/eco business list` shows them.", "Még nincs vállalkozásod. Az `/eco business list` megmutatja őket.", "Du hast noch kein Unternehmen. `/eco business list` zeigt sie.", "まだビジネスがありません。`/eco business list` をご覧ください。"),
    "b_got": ("Your businesses earned **{n:,}** 🪙.", "A vállalkozásaid **{n:,}** 🪙-t hoztak.", "Deine Unternehmen haben **{n:,}** 🪙 verdient.", "ビジネスの収入：**{n:,}** 🪙"),
    "b_sold": ("You sold **{name}** for **{n:,}** 🪙.", "Eladtad: **{name}**, **{n:,}** 🪙-ért.", "Du hast **{name}** für **{n:,}** 🪙 verkauft.", "**{name}** を **{n:,}** 🪙 で売りました。"),
})
PRANK_MIN, PRANK_TARGET = 250, 200
AT = {"en": 0, "hu": 1, "de": 2, "ja": 3}
CHOICES = [app_commands.Choice(name=f"{v[0]} {v[3][0]}", value=k) for k, v in eco.BUSINESSES.items()]


class BankCog(commands.Cog, name="Bank"):
    """Bank, küldetések és vállalkozások."""

    bank = app_commands.Group(name="bank", description="Keep your coins safe.", guild_only=True)
    business = app_commands.Group(name="business", description="Buy businesses that earn coins for you.", guild_only=True)

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot

    async def say(self, i: discord.Interaction, text: str, *, bad: bool = False, title: str | None = None, foot: str | None = None) -> None:
        card = discord.Embed(title=title, description=text, color=Config.COLOR_ERROR if bad else Config.COLOR_PRIMARY)
        if foot:
            card.set_footer(text=foot)
        with literal():
            await i.response.send_message(embed=card, ephemeral=bad, allowed_mentions=discord.AllowedMentions.none())

    async def _start(self, i: discord.Interaction) -> tuple[str, Any, int, int]:
        return await self.bot.db.get_language(i.guild_id), self.bot.db, int(i.guild_id or 0), i.user.id

    async def account(self, gid: int, uid: int) -> dict[str, int]:
        return await self.bot.db.fetch_one("SELECT wallet, bank FROM economy WHERE guild_id = ? AND user_id = ?", (gid, uid)) or {"wallet": 0, "bank": 0}

    # ---------------------------------------------------------------- bank
    @bank.command(name="info", description="Your bank account and how much fits in it.")
    async def bank_info(self, interaction: discord.Interaction) -> None:
        lang, db, gid, uid = await self._start(interaction)
        data, have = await eco.state(db, gid, uid), await self.account(gid, uid)
        text = TEXT(lang, "balance", wallet=have["wallet"], bank=have["bank"], space=eco.bank_space(data))
        price = eco.bank_price(data)
        if price:
            text += "\n\n" + TEXT(lang, "next", space=eco.bank_space(data) * 2, price=price)
        await self.say(interaction, text, title=TEXT(lang, "bank"))

    @staticmethod
    def _amount(value: str, limit: int) -> int | None:
        value = value.strip().lower().replace(" ", "").replace(",", "").replace(".", "")
        if value in ("all", "max", "mind", "alles"):
            return limit
        scale = {"k": 1_000, "m": 1_000_000}.get(value[-1:], 1)
        digits = value[:-1] if scale > 1 else value
        return int(digits) * scale if digits.isascii() and digits.isdigit() and len(digits) < 16 else None

    @bank.command(name="deposit", description="Put coins into the bank.")
    @app_commands.describe(amount="A number like 500 or 10k, or all")
    async def deposit(self, interaction: discord.Interaction, amount: str) -> None:
        lang, db, gid, uid = await self._start(interaction)
        async with eco.lock(gid, uid):
            data, have = await eco.state(db, gid, uid), await self.account(gid, uid)
            room = eco.bank_space(data) - have["bank"]
            n = self._amount(amount, min(have["wallet"], max(room, 0)))
            stop = "amount" if n is None else "full" if room <= 0 or n > room else "nothing" if n <= 0 else None
            if stop is None and not await eco.move(db, gid, uid, n):
                stop = "poor"
        if stop:
            await self.say(interaction, TEXT(lang, stop, n=n or 0), bad=True)
            return
        await eco.progress(db, gid, uid, "bank")
        await self.say(interaction, TEXT(lang, "in", n=n))

    @bank.command(name="withdraw", description="Take coins out of the bank.")
    @app_commands.describe(amount="A number like 500 or 10k, or all")
    async def withdraw(self, interaction: discord.Interaction, amount: str) -> None:
        lang, db, gid, uid = await self._start(interaction)
        async with eco.lock(gid, uid):
            n = self._amount(amount, (await self.account(gid, uid))["bank"])
            stop = "amount" if n is None else "nothing" if n <= 0 else None
            if stop is None and not await eco.move(db, gid, uid, -n):
                stop = "poor"
        await self.say(interaction, TEXT(lang, stop or "out", n=n or 0), bad=bool(stop))

    @bank.command(name="upgrade", description="Make your bank account bigger.")
    async def upgrade(self, interaction: discord.Interaction) -> None:
        lang, db, gid, uid = await self._start(interaction)
        async with eco.change(db, gid, uid) as data:
            price = eco.bank_price(data)
            paid = bool(price) and await db.spend(gid, uid, price)
            if paid:
                data["bank"] = int(data.get("bank") or 0) + 1
        await self.say(interaction, TEXT(lang, "bigger", space=eco.bank_space(data)) if paid else TEXT(lang, "poor", n=price) if price else TEXT(lang, "largest"), bad=not paid)

    # ---------------------------------------------------------------- rewards
    async def _reward(self, i: discord.Interaction, kind: str, low: int, high: int) -> None:
        lang, db, gid, uid = await self._start(i)
        async with eco.change(db, gid, uid) as data:
            left = eco.wait(data, kind)
            if not left:
                coins = eco.roll(low, high)
                eco.used(data, kind)
                await db.credit(gid, uid, coins)
        await self.say(i, TEXT(lang, "wait", at=int(time.time()) + left) if left else TEXT(lang, kind, n=coins), bad=bool(left))

    @app_commands.command(name="weekly", description="Your weekly reward.")
    @app_commands.guild_only()
    async def weekly(self, interaction: discord.Interaction) -> None:
        await self._reward(interaction, "weekly", 1200, 2000)

    @app_commands.command(name="monthly", description="Your monthly reward.")
    @app_commands.guild_only()
    async def monthly(self, interaction: discord.Interaction) -> None:
        await self._reward(interaction, "monthly", 12_000, 18_000)

    @app_commands.command(name="busk", description="Play street music for a few coins.")
    @app_commands.guild_only()
    async def busk(self, interaction: discord.Interaction) -> None:
        lang, db, gid, uid = await self._start(interaction)
        coins = 0
        async with eco.change(db, gid, uid) as data:
            left = eco.wait(data, "busk")
            if not left:
                eco.used(data, "busk")
                coins = eco.roll(5, 60) if eco.roll(1, 100) <= 65 else 0
                if coins:
                    await db.credit(gid, uid, coins)
        await self.say(interaction, TEXT(lang, "wait", at=int(time.time()) + left) if left else TEXT(lang, "busk_yes", n=coins) if coins else TEXT(lang, "busk_no"), bad=bool(left))

    @app_commands.command(name="prank", description="Prank a friend and get a few of their coins.")
    @app_commands.describe(member="Who? Coins in the bank are safe")
    @app_commands.guild_only()
    async def prank(self, interaction: discord.Interaction, member: discord.Member) -> None:
        lang, db, gid, uid = await self._start(interaction)
        if not (await extras.load(db, gid)).get("eco_rob"):
            await self.say(interaction, TEXT(lang, "prank_off"), bad=True)
            return
        if member.bot or member.id == uid:
            await self.say(interaction, TEXT(lang, "prank_self"), bad=True)
            return
        who, stop, coins, won = member.mention, None, 0, False
        async with eco.change(db, gid, uid) as data:
            mine, theirs = await self.account(gid, uid), await self.account(gid, member.id)
            left, guard = eco.wait(data, "prank"), eco.wait(await eco.state(db, gid, member.id), "pranked")
            if left:
                stop = TEXT(lang, "wait", at=int(time.time()) + left)
            elif mine["wallet"] < PRANK_MIN:
                stop = TEXT(lang, "prank_poor", n=PRANK_MIN)
            elif theirs["wallet"] < PRANK_TARGET:
                stop = TEXT(lang, "prank_empty", who=who)
            elif guard:
                stop = TEXT(lang, "prank_guard", who=who)
            else:
                eco.used(data, "prank")
                won = eco.roll(1, 100) <= 42
                loser, winner, purse = (member.id, uid, theirs["wallet"]) if won else (uid, member.id, mine["wallet"])
                coins = max(1, purse * (eco.roll(10, 30) if won else eco.roll(8, 18)) // 100)
                if await db.spend(gid, loser, coins):
                    await db.credit(gid, winner, coins)
        if won:
            async with eco.change(db, gid, member.id) as data:
                eco.used(data, "pranked")
        await self.say(interaction, stop or TEXT(lang, "prank_yes" if won else "prank_no", n=coins, who=who), bad=bool(stop))

    @app_commands.command(name="cooldowns", description="When you can work, play music or take rewards again.")
    @app_commands.guild_only()
    async def cooldowns(self, interaction: discord.Interaction) -> None:
        lang, db, gid, uid = await self._start(interaction)
        now, data = time.time(), await eco.state(db, gid, uid)
        row = await db.fetch_one("SELECT last_daily, last_work FROM economy WHERE guild_id = ? AND user_id = ?", (gid, uid)) or {}
        rows = [("daily", max(0, (row.get("last_daily") or 0) + 86400 - now)), ("work", max(0, (row.get("last_work") or 0) + 3600 - now))]
        rows += [(k, eco.wait(data, k, now)) for k in ("weekly", "monthly", "busk", "prank")]
        await self.say(interaction, "\n".join(f"`/eco {k}` - " + (f"<t:{int(now + left)}:R>" if left > 0 else f"**{TEXT(lang, 'ready')}**") for k, left in rows), title=TEXT(lang, "cooldowns"))

    @app_commands.command(name="quests", description="Three small tasks every day, with rewards.")
    @app_commands.guild_only()
    async def quests(self, interaction: discord.Interaction) -> None:
        lang, db, gid, uid = await self._start(interaction)
        async with eco.change(db, gid, uid) as data:
            rows, paid = eco.quests(data, gid, uid), 0
            for q in rows:
                if q["done"] >= q["goal"] and not q["paid"]:
                    data["quests"]["paid"].append(q["kind"])
                    q["paid"] = True
                    paid += q["coins"]
            if paid:
                await db.credit(gid, uid, paid)
        lines = [f"{'✅' if q['paid'] else '▫️'} **{TEXT(lang, 'q_' + q['kind'], n=q['goal'])}** · {q['done']}/{q['goal']} · {q['coins']:,} 🪙" for q in rows]
        await self.say(interaction, "\n".join(lines) + (f"\n\n{TEXT(lang, 'q_paid', n=paid)}" if paid else ""), title=TEXT(lang, "quests"), foot=TEXT(lang, "q_foot"))

    # ---------------------------------------------------------------- businesses
    @business.command(name="list", description="All businesses, their price and your income.")
    async def business_list(self, interaction: discord.Interaction) -> None:
        lang, db, gid, uid = await self._start(interaction)
        have = (await eco.state(db, gid, uid)).get("business") or {}
        lines = []
        for key, (emoji, price, income, names) in eco.BUSINESSES.items():
            own = have.get(key)
            row = TEXT(lang, "b_own", level=own["level"], income=income * own["level"], store=eco.business_store(key, own)) if own else TEXT(lang, "b_row", income=income, price=price)
            lines.append(f"{emoji} **{names[AT.get(lang, 0)]}**\n-# {row}")
        await self.say(interaction, "\n".join(lines), title=TEXT(lang, "shops"), foot=TEXT(lang, "b_foot"))

    @business.command(name="buy", description="Buy a business or raise its level.")
    @app_commands.describe(name="Which business?")
    @app_commands.choices(name=CHOICES)
    async def business_buy(self, interaction: discord.Interaction, name: str) -> None:
        lang, db, gid, uid = await self._start(interaction)
        label, bad = eco.BUSINESSES[name][3][AT.get(lang, 0)], True
        async with eco.change(db, gid, uid) as data:
            have = data.setdefault("business", {})
            own = have.get(name)
            level = own["level"] if own else 0
            price = eco.business_price(name, level)
            if price is None:
                text = TEXT(lang, "b_top", name=label)
            elif not await db.spend(gid, uid, price):
                text = TEXT(lang, "poor", n=price)
            else:
                if own:   # what it earned so far belongs to the old level
                    await db.credit(gid, uid, eco.business_store(name, own))
                have[name] = {"level": level + 1, "at": int(time.time())}
                text, bad = TEXT(lang, "b_up" if own else "b_new", name=label, level=level + 1), False
        await self.say(interaction, text, bad=bad)

    @business.command(name="collect", description="Collect what your businesses earned.")
    async def business_collect(self, interaction: discord.Interaction) -> None:
        lang, db, gid, uid = await self._start(interaction)
        async with eco.change(db, gid, uid) as data:
            have = data.get("business") or {}
            coins = sum(eco.business_store(k, v) for k, v in have.items() if k in eco.BUSINESSES)
            if coins:
                for own in have.values():
                    own["at"] = int(time.time())
                await db.credit(gid, uid, coins)
        await self.say(interaction, TEXT(lang, "b_got", n=coins) if have else TEXT(lang, "b_empty"), bad=not have)

    @business.command(name="sell", description="Sell a business for half of what you paid.")
    @app_commands.describe(name="Which business?")
    @app_commands.choices(name=CHOICES)
    async def business_sell(self, interaction: discord.Interaction, name: str) -> None:
        lang, db, gid, uid = await self._start(interaction)
        coins = 0
        async with eco.change(db, gid, uid) as data:
            own = (data.get("business") or {}).pop(name, None)
            if own:
                coins = eco.business_store(name, own) + sum(eco.BUSINESSES[name][1] * n for n in range(1, own["level"] + 1)) // 2
                await db.credit(gid, uid, coins)
        await self.say(interaction, TEXT(lang, "b_sold", name=eco.BUSINESSES[name][3][AT.get(lang, 0)], n=coins) if own else TEXT(lang, "b_none"), bad=not own)


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(BankCog(bot))
