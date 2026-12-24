"""Verification of new members: one click, a picture code, or a small sum.

Everything is set up with /verify and /settings. The settings live in the extras document (``verify_…``).
"""
from __future__ import annotations

import asyncio
import io
import logging
import random
import secrets
import time
from pathlib import Path
from typing import Any

import discord
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from bot.core.features import running
from bot.core.reply_language import literal
from bot.core.texts import speaker
from bot.core.utils import change_rules
from bot.services import extras

logger = logging.getLogger("bot.verification")
MODES = ("button", "code", "math")
FAILS = ("wait", "kick")
FONT = Path(__file__).resolve().parent.parent / "assets" / "fonts" / "Jost-Variable.ttf"
LETTERS = "ACDEFHJKLMNPRTUVWXY34679"     # nothing that looks like something else
CODE_LENGTH, CODE_TTL, LINK_TTL, LOCK = 5, 300, 900, 600
BUTTON = "vantiq:verify"
# Roles with one of these are never handed out automatically or to many members at once.
POWERFUL = discord.Permissions(administrator=True, manage_guild=True, manage_roles=True, manage_channels=True, manage_webhooks=True,
                               ban_members=True, kick_members=True, moderate_members=True, manage_messages=True, mention_everyone=True)

TEXT = {
    "title": ("Verification", "Verifikáció", "Verifizierung", "認証"),
    "text": ("Press the button to get access to **{server}**.", "Nyomd meg a gombot, hogy bejuss ide: **{server}**.", "Klicke auf den Button, um Zugang zu **{server}** zu bekommen.", "ボタンを押すと **{server}** に参加できます。"),
    "button": ("Verify", "Verifikáció", "Verifizieren", "認証する"),
    "off": ("Verification is turned off on this server.", "Ezen a szerveren ki van kapcsolva a verifikáció.", "Die Verifizierung ist auf diesem Server aus.", "このサーバーでは認証が無効です。"),
    "already": ("You are already verified.", "Már verifikálva vagy.", "Du bist schon verifiziert.", "すでに認証済みです。"),
    "done": ("✅ You are verified. Welcome!", "✅ Sikeres verifikáció. Üdv nálunk!", "✅ Du bist verifiziert. Willkommen!", "✅ 認証されました。ようこそ！"),
    "young": ("Your Discord account must be at least {n} days old.", "A Discord-fiókodnak legalább {n} naposnak kell lennie.", "Dein Discord-Konto muss mindestens {n} Tage alt sein.", "Discord アカウントは作成から {n} 日以上経過している必要があります。"),
    "locked": ("Too many wrong answers. Try again {when}.", "Túl sok hibás válasz. Próbáld újra: {when}.", "Zu viele falsche Antworten. Versuche es {when} erneut.", "間違いが多すぎます。{when} にもう一度お試しください。"),
    "broken": ("Verification isn't set up correctly. Please tell a moderator.", "A verifikáció nincs jól beállítva. Szólj egy moderátornak.", "Die Verifizierung ist nicht richtig eingerichtet. Bitte sag einem Moderator Bescheid.", "認証の設定に問題があります。モデレーターに連絡してください。"),
    "code": ("Type the {n} characters from the picture.", "Írd be a képen látható {n} karaktert.", "Gib die {n} Zeichen aus dem Bild ein.", "画像の {n} 文字を入力してください。"),
    "enter": ("Enter code", "Kód beírása", "Code eingeben", "コードを入力"),
    "again": ("New picture", "Új kép", "Neues Bild", "別の画像"),
    "field": ("Code from the picture", "Kód a képről", "Code aus dem Bild", "画像のコード"),
    "math": ("How much is **{sum}**?", "Mennyi **{sum}**?", "Wie viel ist **{sum}**?", "**{sum}** はいくつですか？"),
    "wrong": ("That's not right. Tries left: {n}", "Ez nem jó. Hátralévő próbálkozás: {n}", "Das stimmt nicht. Verbleibende Versuche: {n}", "正しくありません。残り {n} 回"),
    "retry_code": ("Press “New picture” for another code.", "Nyomd meg az „Új kép” gombot egy másik kódért.", "Klicke auf „Neues Bild“ für einen anderen Code.", "「別の画像」を押して新しいコードを表示してください。"),
    "retry_math": ("Press the button on the panel again.", "Nyomd meg újra a panel gombját.", "Klicke noch einmal auf den Button im Panel.", "もう一度パネルのボタンを押してください。"),
    "expired": ("This took too long. Press the button on the panel again.", "Ez túl sokáig tartott. Nyomd meg újra a panel gombját.", "Das hat zu lange gedauert. Klicke noch einmal auf den Button im Panel.", "時間切れです。もう一度パネルのボタンを押してください。"),
    "open": ("Open page", "Oldal megnyitása", "Seite öffnen", "ページを開く"),
    "kick_wrong": ("Verification failed", "Sikertelen verifikáció", "Verifizierung fehlgeschlagen", "認証失敗"),
    "log_ok": ("✅ {member} is verified ({how}).", "✅ {member} verifikálta magát ({how}).", "✅ {member} ist verifiziert ({how}).", "✅ {member} が認証されました（{how}）。"),
    "log_manual": ("✅ {member} was verified by {by}.", "✅ {member} tagot verifikálta: {by}.", "✅ {member} wurde von {by} verifiziert.", "✅ {member} は {by} によって認証されました。"),
    "log_kick": ("👢 {member} was kicked: {why}", "👢 {member} kirúgva: {why}", "👢 {member} wurde gekickt: {why}", "👢 {member} をキックしました：{why}"),
    "log_locked": ("⚠️ {member} answered wrong {n} times.", "⚠️ {member} {n} alkalommal hibázott.", "⚠️ {member} hat {n}-mal falsch geantwortet.", "⚠️ {member} が {n} 回間違えました。"),
    "too_slow": ("not verified in {n} minutes", "{n} percen belül nem verifikálta magát", "nicht innerhalb von {n} Minuten verifiziert", "{n} 分以内に認証しませんでした"),
    "how_button": ("button", "gomb", "Button", "ボタン"), "how_code": ("picture code", "képes kód", "Bildcode", "画像コード"),
    "how_math": ("sum", "számolás", "Rechnung", "計算"),
}
say = speaker(TEXT)

_codes: dict[tuple[int, int], tuple[str, float]] = {}       # (guild, user) -> answer, end
_wrong: dict[tuple[int, int], tuple[int, float]] = {}       # (guild, user) -> wrong answers, time of the last one


async def load(db: Any, guild_id: int) -> dict[str, Any]:
    return await extras.load(db, guild_id)


def usable(guild: discord.Guild, role_id: Any) -> discord.Role | None:
    role = guild.get_role(int(role_id)) if role_id else None
    me = guild.me
    return role if role and not role.managed and not role.is_default() and not role.permissions.value & POWERFUL.value \
        and me.guild_permissions.manage_roles and role < me.top_role else None


def problem(guild: discord.Guild, cfg: dict[str, Any]) -> str | None:
    """What stops the panel, as a Hungarian message."""
    if not cfg["verify_role_id"] or guild.get_role(int(cfg["verify_role_id"])) is None:
        return "Válaszd ki a rangot, amit a tag a verifikáció után kap."
    for key in ("verify_role_id", "verify_new_role_id"):
        role = guild.get_role(int(cfg[key])) if cfg[key] else None
        if role and role.permissions.value & POWERFUL.value:
            return f"@{role.name}: ez a rang moderátori jogot ad, ezért nem adható automatikusan."
        if role and usable(guild, role.id) is None:
            return f"@{role.name}: ezt a rangot a bot nem tudja kiosztani. Húzd a bot rangját fölé, és add meg neki a „Rangok kezelése” jogot."
    channel = guild.get_channel(int(cfg["verify_channel_id"])) if cfg["verify_channel_id"] else None
    if not isinstance(channel, discord.TextChannel):
        return "Válassz csatornát."
    rights = channel.permissions_for(guild.me)
    if not (rights.view_channel and rights.send_messages and rights.embed_links):
        return f"A botnak nincs joga üzenetet küldeni ide: #{channel.name}"
    return None


# ------------------------------------------------------------------------------------------- panel
class PanelView(discord.ui.View):
    """The button under the panel. It is found by its id, so it works after a restart."""

    def __init__(self, label: str = "Verify") -> None:
        super().__init__(timeout=None)
        self.verify.label = label[:80]

    @discord.ui.button(custom_id=BUTTON, emoji="✅", style=discord.ButtonStyle.success)
    async def verify(self, interaction: discord.Interaction, _button: discord.ui.Button) -> None:
        await begin(interaction)


def panel(guild: discord.Guild, cfg: dict[str, Any], lang: str) -> tuple[discord.Embed, PanelView]:
    text = (cfg["verify_text"] or say(lang, "text", server=guild.name)).replace("{server}", guild.name)
    color = cfg["verify_color"] if isinstance(cfg["verify_color"], str) and len(cfg["verify_color"]) == 7 else "#57F287"
    embed = discord.Embed(title=(cfg["verify_title"] or say(lang, "title"))[:256], description=text[:4096], color=int(color[1:], 16))
    if guild.icon:
        embed.set_thumbnail(url=guild.icon.url)
    return embed, PanelView(cfg["verify_button"] or say(lang, "button"))


async def publish(bot: Any, guild: discord.Guild) -> str | None:
    """Send the panel, or change the one that is already there. Returns the problem in Hungarian."""
    cfg = await load(bot.db, guild.id)
    wrong = problem(guild, cfg)
    if wrong:
        return wrong
    lang = await bot.db.get_language(guild.id)
    embed, view = panel(guild, cfg, lang)
    channel, place = guild.get_channel(int(cfg["verify_channel_id"])), cfg["verify_message"] or {}
    try:
        with literal():
            if place.get("channel") == channel.id:
                try:
                    await channel.get_partial_message(place["message"]).edit(embed=embed, view=view)
                    return None
                except discord.NotFound:
                    pass
            message = await channel.send(embed=embed, view=view)
    except discord.HTTPException as exc:
        return f"Discord elutasította: {exc.text or exc}"
    if place.get("channel") and place["channel"] != channel.id:
        old = guild.get_channel(place["channel"])
        if isinstance(old, discord.TextChannel):
            try:
                await old.get_partial_message(place["message"]).delete()
            except discord.HTTPException:
                pass
    await bot.db.update_extras(guild.id, verify_message={"channel": channel.id, "message": message.id})
    return None


# ------------------------------------------------------------------------------------------- answers
def picture(code: str) -> bytes:
    """The code with a different angle, size and place for every letter, over lines and dots."""
    rnd, width, height = random.SystemRandom(), 420, 150
    img = Image.new("RGB", (width, height), "#1B2126")
    pen = ImageDraw.Draw(img)
    for _ in range(9):
        shade = rnd.randint(55, 105)
        pen.line([(rnd.randint(-20, width), rnd.randint(0, height)), (rnd.randint(0, width + 20), rnd.randint(0, height))], fill=(shade, shade + 8, shade + 18), width=rnd.randint(2, 4))
    step = (width - 60) // len(code)
    for i, char in enumerate(code):
        font = ImageFont.truetype(str(FONT), rnd.randint(68, 86))
        font.set_variation_by_axes([rnd.randint(600, 900)])
        tile = Image.new("RGBA", (120, 130), (0, 0, 0, 0))
        color = rnd.choice(((139, 180, 255), (255, 196, 120), (160, 235, 190), (245, 170, 220), (240, 240, 245)))
        ImageDraw.Draw(tile).text((60, 65), char, color, font, "mm")
        tile = tile.rotate(rnd.uniform(-26, 26), Image.Resampling.BICUBIC)
        img.paste(tile, (30 + i * step + step // 2 - 60 + rnd.randint(-6, 6), 10 + rnd.randint(-14, 14)), tile)
    for _ in range(4):
        shade = rnd.randint(110, 150)
        pen.arc([rnd.randint(-80, 160), rnd.randint(-60, 60), rnd.randint(240, 520), rnd.randint(80, 220)], rnd.randint(0, 180), rnd.randint(190, 360), fill=(shade, shade, shade + 14), width=2)
    pen.point([(rnd.randrange(width), rnd.randrange(height)) for _ in range(900)], fill="#7C8896")
    out = io.BytesIO()
    img.filter(ImageFilter.GaussianBlur(.6)).save(out, "PNG")
    return out.getvalue()


def _remember(key: tuple[int, int], answer: str) -> None:
    now = time.time()
    if len(_codes) > 5000:
        for old in [k for k, v in _codes.items() if v[1] < now]:
            del _codes[old]
    _codes[key] = (answer, now + CODE_TTL)


def lock_end(key: tuple[int, int], tries: int) -> int | None:
    """When this member may try again, or None."""
    count, last = _wrong.get(key, (0, 0.0))
    if time.time() - last >= LOCK:
        _wrong.pop(key, None)
        return None
    return int(last + LOCK) if count >= tries else None


class CodeView(discord.ui.View):
    def __init__(self, lang: str) -> None:
        super().__init__(timeout=CODE_TTL)
        self.enter.label, self.again.label = say(lang, "enter"), say(lang, "again")

    @discord.ui.button(style=discord.ButtonStyle.primary, custom_id=BUTTON + ":enter")
    async def enter(self, interaction: discord.Interaction, _button: discord.ui.Button) -> None:
        await interaction.response.send_modal(CodeModal(await interaction.client.db.get_language(interaction.guild_id)))

    @discord.ui.button(style=discord.ButtonStyle.secondary, custom_id=BUTTON + ":again")
    async def again(self, interaction: discord.Interaction, _button: discord.ui.Button) -> None:
        await begin(interaction, edit=True)


class CodeModal(discord.ui.Modal):
    def __init__(self, lang: str) -> None:
        super().__init__(title=say(lang, "title"), timeout=CODE_TTL, custom_id=BUTTON + ":modal")
        self.box = discord.ui.TextInput(label=say(lang, "field"), min_length=1, max_length=12)
        self.add_item(self.box)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await answer(interaction, self.box.value.strip().upper().replace(" ", ""), "code")


class MathView(discord.ui.View):
    def __init__(self, options: list[int]) -> None:
        super().__init__(timeout=CODE_TTL)
        for n in options:
            button = discord.ui.Button(label=str(n), style=discord.ButtonStyle.secondary, custom_id=f"{BUTTON}:sum:{n}")
            button.callback = self._picked(str(n))   # type: ignore[method-assign]
            self.add_item(button)

    @staticmethod
    def _picked(value: str) -> Any:
        async def callback(interaction: discord.Interaction) -> None:
            await answer(interaction, value, "math")
        return callback


async def _say(interaction: discord.Interaction, text: str) -> None:
    with literal():
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)


async def _allowed(interaction: discord.Interaction) -> tuple[dict[str, Any], str] | None:
    """The settings and the language, or None when this member can't start (and was told why)."""
    member, bot = interaction.user, interaction.client
    if not isinstance(member, discord.Member):
        return None
    cfg, lang = await load(bot.db, member.guild.id), await bot.db.get_language(member.guild.id)
    if not cfg["verify_enabled"]:
        await _say(interaction, say(lang, "off"))
        return None
    if any(r.id == int(cfg["verify_role_id"] or 0) for r in member.roles):
        await _say(interaction, say(lang, "already"))
        return None
    if usable(member.guild, cfg["verify_role_id"]) is None:
        await _say(interaction, say(lang, "broken"))
        return None
    if (discord.utils.utcnow() - member.created_at).days < int(cfg["verify_min_age_days"]):
        await _say(interaction, say(lang, "young", n=cfg["verify_min_age_days"]))
        return None
    until = lock_end((member.guild.id, member.id), int(cfg["verify_tries"]))
    if until:
        await _say(interaction, say(lang, "locked", when=f"<t:{until}:R>"))
        return None
    return cfg, lang


async def begin(interaction: discord.Interaction, edit: bool = False) -> None:
    """The panel button: ask the question of this server's mode."""
    state = await _allowed(interaction)
    if state is None:
        return
    cfg, lang = state
    member, mode = interaction.user, cfg["verify_mode"]
    key = (member.guild.id, member.id)
    if mode == "code":
        code = "".join(secrets.choice(LETTERS) for _ in range(CODE_LENGTH))
        _remember(key, code)
        file = discord.File(io.BytesIO(await asyncio.to_thread(picture, code)), "code.png")
        with literal():
            if edit:
                await interaction.response.edit_message(content=say(lang, "code", n=CODE_LENGTH), attachments=[file], view=CodeView(lang))
            else:
                await interaction.response.send_message(say(lang, "code", n=CODE_LENGTH), file=file, view=CodeView(lang), ephemeral=True)
    elif mode == "math":
        a, b = 2 + secrets.randbelow(18), 2 + secrets.randbelow(18)
        options = {a + b}
        while len(options) < 4:
            options.add(max(1, a + b + secrets.randbelow(15) - 7))
        _remember(key, str(a + b))
        with literal():
            await interaction.response.send_message(say(lang, "math", sum=f"{a} + {b}"), view=MathView(sorted(options)), ephemeral=True)
    else:
        await interaction.response.defer(ephemeral=True, thinking=True)
        ok = await grant(interaction.client, member, cfg, "button")
        await _say(interaction, say(lang, "done" if ok else "broken"))


async def answer(interaction: discord.Interaction, value: str, how: str) -> None:
    state = await _allowed(interaction)
    if state is None:
        return
    cfg, lang = state
    member = interaction.user
    key = (member.guild.id, member.id)
    wanted, end = _codes.pop(key, ("", 0.0))
    if end < time.time():
        await _say(interaction, say(lang, "expired"))
        return
    if secrets.compare_digest(wanted.encode(), value.encode()):
        await interaction.response.defer(ephemeral=True, thinking=True)
        ok = await grant(interaction.client, member, cfg, how)
        await _say(interaction, say(lang, "done" if ok else "broken"))
        return
    left = await missed(interaction.client, member, cfg, lang)
    until = lock_end(key, int(cfg["verify_tries"]))
    if left:
        await _say(interaction, f"{say(lang, 'wrong', n=left)}\n{say(lang, f'retry_{how}')}")
    elif until:
        await _say(interaction, say(lang, "locked", when=f"<t:{until}:R>"))


async def missed(bot: Any, member: discord.Member, cfg: dict[str, Any], lang: str) -> int:
    """Counts a wrong answer. Returns how many are left; at 0 the member waits or is kicked."""
    key, tries = (member.guild.id, member.id), int(cfg["verify_tries"])
    count = _wrong.get(key, (0, 0.0))[0] + 1
    _wrong[key] = (count, time.time())
    if count < tries:
        return tries - count
    await report(bot, member.guild, cfg, say(lang, "log_locked", member=_who(member), n=count), 0xFEE75C)
    if cfg["verify_fail"] == "kick":
        await kick(bot, member, cfg, say(lang, "kick_wrong"), lang)
    return 0


# ------------------------------------------------------------------------------------------- results
def _who(member: Any) -> str:
    return f"{member.mention} (`{member.name}`, `{member.id}`)"


async def report(bot: Any, guild: discord.Guild, cfg: dict[str, Any], text: str, color: int = 0x57F287) -> None:
    channel = guild.get_channel(int(cfg["verify_log_id"])) if cfg["verify_log_id"] else None
    if not isinstance(channel, discord.TextChannel):
        return
    try:
        with literal():
            await channel.send(embed=discord.Embed(description=text, color=color, timestamp=discord.utils.utcnow()), allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException as exc:
        logger.info("Verifikációs napló nem küldhető (guild=%s): %s", guild.id, exc)


async def grant(bot: Any, member: discord.Member, cfg: dict[str, Any], how: str, by: Any = None) -> bool:
    """Gives the role and takes the one for new members."""
    guild, role, old = member.guild, usable(member.guild, cfg["verify_role_id"]), usable(member.guild, cfg["verify_new_role_id"])
    if role is None:
        return False
    try:
        await member.add_roles(role, reason="Verified")
        if old and old in member.roles and old != role:
            await member.remove_roles(old, reason="Verified")
    except discord.HTTPException as exc:
        logger.warning("Verifikációs rang nem adható (guild=%s): %s", guild.id, exc)
        return False
    _wrong.pop((guild.id, member.id), None)
    await bot.db.execute("INSERT INTO verified (guild_id, user_id, at) VALUES (?, ?, ?) ON CONFLICT(guild_id, user_id) DO UPDATE SET at = excluded.at", (guild.id, member.id, int(time.time())))
    lang = await bot.db.get_language(guild.id)
    await report(bot, guild, cfg, say(lang, "log_manual", member=_who(member), by=by.mention) if by else say(lang, "log_ok", member=_who(member), how=say(lang, f"how_{how}")))
    return True


async def kick(bot: Any, member: discord.Member, cfg: dict[str, Any], why: str, lang: str) -> bool:
    guild = member.guild
    if not guild.me.guild_permissions.kick_members or member.top_role >= guild.me.top_role or member.id == guild.owner_id:
        return False
    try:
        await member.kick(reason=why)
    except discord.HTTPException as exc:
        logger.info("Verifikáció: %s nem rúgható ki (guild=%s): %s", member.id, guild.id, exc)
        return False
    await report(bot, guild, cfg, say(lang, "log_kick", member=_who(member), why=why), 0xED4245)
    return True


async def joined(bot: Any, member: discord.Member) -> None:
    if not running(bot, "verification"):
        return
    cfg = await load(bot.db, member.guild.id)
    role = usable(member.guild, cfg["verify_new_role_id"]) if cfg["verify_enabled"] else None
    if role and not member.bot:
        try:
            await member.add_roles(role, reason="Not verified yet")
        except discord.HTTPException as exc:
            logger.info("Új tag rangja nem adható (guild=%s): %s", member.guild.id, exc)


async def sweep(bot: Any, guild: discord.Guild, cfg: dict[str, Any]) -> int:
    """Kicks who joined after verification was turned on and didn't finish in time. At most ten in one round."""
    minutes, role = int(cfg["verify_kick_minutes"]), guild.get_role(int(cfg["verify_role_id"] or 0))
    if not minutes or role is None or not cfg["verify_since"]:
        return 0
    now, lang, done = time.time(), await bot.db.get_language(guild.id), 0
    for member in list(guild.members):
        if member.bot or member.joined_at is None or role in member.roles or member.guild_permissions.manage_messages:
            continue
        came = member.joined_at.timestamp()
        if came >= cfg["verify_since"] and now - came > minutes * 60 and await kick(bot, member, cfg, say(lang, "too_slow", n=minutes), lang):
            done += 1
            if done == 10:
                break
    return done


# ------------------------------------------------------------------------------------------- closing the other channels
async def close_channels(bot: Any, guild: discord.Guild, cfg: dict[str, Any]) -> tuple[int, int]:
    """Channels that everyone sees become visible for verified members only. Private channels are never touched.

    What was changed is written down, so ``open_channels`` can put it back.
    """
    role, saved, done, failed = usable(guild, cfg["verify_role_id"]), dict(cfg["verify_closed"] or {}), 0, 0
    if role is None:
        return 0, 0
    keep = int(cfg["verify_channel_id"] or 0)
    for channel in guild.channels:
        if channel.id == keep or str(channel.id) in saved or not channel.permissions_for(guild.default_role).view_channel:
            continue
        before = [channel.overwrites_for(guild.default_role).view_channel, channel.overwrites_for(role).view_channel]
        try:
            if not guild.me.guild_permissions.administrator:   # the bot must not lock itself out
                await change_rules(channel, guild.me, "Verification", view_channel=True)
            await change_rules(channel, role, "Verification", view_channel=True)
            await change_rules(channel, guild.default_role, "Verification", view_channel=False)
            saved[str(channel.id)] = before
            done += 1
        except discord.HTTPException:
            failed += 1
    await bot.db.update_extras(guild.id, verify_closed=saved)
    panel_channel = guild.get_channel(keep)
    if panel_channel is not None:
        try:
            await change_rules(panel_channel, guild.default_role, "Verification", view_channel=True, send_messages=False)
        except discord.HTTPException:
            failed += 1
    return done, failed


async def open_channels(bot: Any, guild: discord.Guild, cfg: dict[str, Any]) -> tuple[int, int]:
    role, left, done, failed = guild.get_role(int(cfg["verify_role_id"] or 0)), {}, 0, 0
    for cid, before in dict(cfg["verify_closed"] or {}).items():
        channel = guild.get_channel(int(cid))
        if channel is None:
            continue
        try:
            await change_rules(channel, guild.default_role, "Verification", view_channel=before[0])
            if role:
                await change_rules(channel, role, "Verification", view_channel=before[1])
            done += 1
        except discord.HTTPException:
            left[cid] = before
            failed += 1
    await bot.db.update_extras(guild.id, verify_closed=left)
    return done, failed
