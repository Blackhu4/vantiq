"""Verification of new members. The rules are in bot/services/verification.py."""
from __future__ import annotations

import logging
import time

import discord
from discord import app_commands
from discord.ext import commands, tasks

from bot.cogs.roles import Ask, note
from bot.core.bot import CommunityBot
from bot.core.features import running
from bot.core.reply_language import literal, translate
from bot.core.texts import speaker
from bot.services import verification as vf

logger = logging.getLogger("bot.verification")
OK, BAD, INFO = 0x57F287, 0xED4245, 0x5865F2
TEXT = {
    "ready": ("The panel is in {channel}. Verified members get {role}. More: `/settings`.", "A panel itt van: {channel}. A verifikált tagok ezt kapják: {role}. A többi: `/settings`.", "Das Panel ist in {channel}. Verifizierte Mitglieder bekommen {role}. Mehr: `/settings`.", "パネルを {channel} に設置しました。認証済みのメンバーには {role} が付きます。その他の設定：`/settings`"),
    "tip": ("Members who are already here: `/role all` gives them {role}.", "A mostani tagoknak a `/role all` paranccsal adhatod meg ezt a rangot: {role}.", "Für die jetzigen Mitglieder: `/role all` gibt ihnen {role}.", "既存のメンバーには `/role all` で {role} を付けられます。"),
    "make": ("I can't create a role. Give me the Manage Roles permission or choose a role.", "Nem tudok rangot létrehozni. Adj „Rangok kezelése” jogot, vagy válassz egy meglévő rangot.", "Ich kann keine Rolle erstellen. Gib mir „Rollen verwalten“ oder wähle eine Rolle.", "ロールを作成できません。「ロールの管理」権限を付けるか、ロールを選んでください。"),
    "sent": ("The panel is up to date.", "A panel friss.", "Das Panel ist aktuell.", "パネルを更新しました。"),
    "done": ("{member} is verified.", "{member} verifikálva.", "{member} ist verifiziert.", "{member} を認証しました。"),
    "cant": ("I can't give the role. Check it with `/verify status`.", "Nem tudom megadni a rangot. Nézd meg: `/verify status`.", "Ich kann die Rolle nicht geben. Prüfe `/verify status`.", "ロールを付けられません。`/verify status` で確認してください。"),
    "status": ("Verification", "Verifikáció", "Verifizierung", "認証"),
    "on": ("On", "Bekapcsolva", "An", "有効"), "off": ("Off", "Kikapcsolva", "Aus", "無効"),
    "mode": ("Mode", "Mód", "Modus", "方式"), "role": ("Role", "Rang", "Rolle", "ロール"), "channel": ("Channel", "Csatorna", "Kanal", "チャンネル"),
    "count": ("Verified", "Verifikálva", "Verifiziert", "認証済み"), "fault": ("Problem", "Hiba", "Problem", "問題"),
    "ask_close": ("New members will only see {channel}. Every channel that everyone can see now will be visible for {role} only. Private channels stay as they are. First give {role} to your current members and bots with `/role all`. Continue?",
                  "Az új tagok csak ezt látják majd: {channel}. Ami most mindenkinek látszik, azt csak {role} látja. A privát csatornák nem változnak. Előbb add oda a mostani tagoknak és botoknak ezt a rangot a `/role all` paranccsal: {role}. Folytatod?",
                  "Neue Mitglieder sehen nur noch {channel}. Jeder Kanal, den jetzt alle sehen, ist dann nur für {role} sichtbar. Private Kanäle bleiben gleich. Gib {role} vorher mit `/role all` an deine jetzigen Mitglieder und Bots. Fortfahren?",
                  "新しいメンバーには {channel} だけが表示されます。現在全員に見えるチャンネルは {role} だけに表示されます。非公開チャンネルは変わりません。先に `/role all` で既存のメンバーとボットに {role} を付けてください。続けますか？"),
    "closed": ("{n} channels are now for verified members only. `/verify open` undoes this.", "{n} csatornát most csak a verifikált tagok látnak. Visszavonás: `/verify open`.", "{n} Kanäle sind jetzt nur für verifizierte Mitglieder. `/verify open` macht das rückgängig.", "{n} 個のチャンネルを認証済みメンバー専用にしました。`/verify open` で元に戻せます。"),
    "opened": ("{n} channels are visible for everyone again.", "{n} csatorna újra mindenkinek látszik.", "{n} Kanäle sind wieder für alle sichtbar.", "{n} 個のチャンネルを再び全員に表示しました。"),
    "failed": ("Failed for {n} channels: I need Manage Channels there.", "{n} csatornánál nem sikerült: ott kell a „Csatornák kezelése” jog.", "Bei {n} Kanälen fehlgeschlagen: Dort fehlt mir „Kanäle verwalten“.", "{n} 個のチャンネルで失敗しました。「チャンネルの管理」権限が必要です。"),
    "cancelled": ("Cancelled.", "Megszakítva.", "Abgebrochen.", "キャンセルしました。"),
}
say = speaker(TEXT)


class VerificationCog(commands.Cog, name="Verifikáció"):
    """Új tagok ellenőrzése: gomb, képes kód vagy számolás."""

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        self.bot.add_view(vf.PanelView())
        self.sweep.start()

    async def cog_unload(self) -> None:
        self.sweep.cancel()

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        await vf.joined(self.bot, member)

    @tasks.loop(minutes=1)
    async def sweep(self) -> None:
        if not running(self.bot, "verification"):
            return
        for gid in await self.bot.db.verification_guilds():
            guild = self.bot.get_guild(gid)
            if guild is None or guild.unavailable:
                continue
            try:
                cfg = await vf.load(self.bot.db, gid)
                if cfg["verify_enabled"]:
                    await vf.sweep(self.bot, guild, cfg)
            except Exception:  # noqa: BLE001 - one server must not stop the others
                logger.exception("Verifikáció: időkorlát hiba (guild=%s)", gid)

    @sweep.before_loop
    async def _before(self) -> None:
        try:
            await self.bot.wait_until_ready()
        except RuntimeError:
            pass

    # ---------------------------------------------------------------- commands
    group = app_commands.Group(name="verify", description="Check new members before they get in.", guild_only=True,
                               default_permissions=discord.Permissions(manage_guild=True))

    async def _lang(self, interaction: discord.Interaction) -> str:
        return await self.bot.db.get_language(interaction.guild_id)

    @staticmethod
    async def _reply(interaction: discord.Interaction, text: str, color: int = OK) -> None:
        with literal():
            await interaction.followup.send(embed=note(text, color), ephemeral=True)

    @group.command(name="setup", description="Turn on verification and send the panel.")
    @app_commands.describe(channel="Where the panel goes", role="What verified members get (empty = a new role)")
    @app_commands.choices(mode=[app_commands.Choice(name="One click", value="button"), app_commands.Choice(name="Code from a picture", value="code"),
                                app_commands.Choice(name="Small sum", value="math")])
    async def setup_cmd(self, interaction: discord.Interaction, channel: discord.TextChannel, mode: str = "code", role: discord.Role | None = None) -> None:
        await interaction.response.defer(ephemeral=True)
        guild, lang = interaction.guild, await self._lang(interaction)
        cfg = await vf.load(self.bot.db, guild.id)
        role = role or (guild.get_role(int(cfg["verify_role_id"])) if cfg["verify_role_id"] else None)
        if role is None:
            try:
                role = await guild.create_role(name="Verified", permissions=discord.Permissions.none(), reason="Verification")
            except discord.HTTPException:
                return await self._reply(interaction, say(lang, "make"), BAD)
        new = {"verify_channel_id": channel.id, "verify_role_id": role.id, "verify_mode": mode}
        wrong = vf.problem(guild, {**cfg, **new})
        if wrong:
            return await self._reply(interaction, translate(wrong, lang), BAD)
        await self.bot.db.update_extras(guild.id, **new, verify_enabled=1, verify_since=cfg["verify_since"] if cfg["verify_enabled"] else int(time.time()))
        wrong = await vf.publish(self.bot, guild)
        if wrong:
            return await self._reply(interaction, translate(wrong, lang), BAD)
        await self._reply(interaction, f"{say(lang, 'ready', channel=channel.mention, role=role.mention)}\n{say(lang, 'tip', role=role.mention)}")

    @group.command(name="panel", description="Send or refresh the verification panel.")
    async def panel(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        lang, wrong = await self._lang(interaction), await vf.publish(self.bot, interaction.guild)
        await self._reply(interaction, translate(wrong, lang) if wrong else say(lang, "sent"), BAD if wrong else OK)

    @group.command(name="member", description="Verify a member yourself.")
    async def member(self, interaction: discord.Interaction, member: discord.Member) -> None:
        await interaction.response.defer(ephemeral=True)
        lang, cfg = await self._lang(interaction), await vf.load(self.bot.db, interaction.guild_id)
        ok = await vf.grant(self.bot, member, cfg, "button", by=interaction.user)
        await self._reply(interaction, say(lang, "done", member=member.mention) if ok else say(lang, "cant"), OK if ok else BAD)

    @group.command(name="status", description="Show the settings and problems of verification.")
    async def status(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        lang, cfg, guild = await self._lang(interaction), await vf.load(self.bot.db, interaction.guild_id), interaction.guild
        wrong = vf.problem(guild, cfg) if cfg["verify_enabled"] else None
        count = await self.bot.db.fetch_one("SELECT COUNT(*) AS n FROM verified WHERE guild_id = ?", (guild.id,))
        embed = discord.Embed(title=say(lang, "status"), color=BAD if wrong else OK if cfg["verify_enabled"] else INFO, description=say(lang, "on" if cfg["verify_enabled"] else "off"))
        embed.add_field(name=say(lang, "mode"), value=vf.say(lang, f"how_{cfg['verify_mode']}"))
        embed.add_field(name=say(lang, "role"), value=f"<@&{cfg['verify_role_id']}>" if cfg["verify_role_id"] else "-")
        embed.add_field(name=say(lang, "channel"), value=f"<#{cfg['verify_channel_id']}>" if cfg["verify_channel_id"] else "-")
        embed.add_field(name=say(lang, "count"), value=f"{count['n']:,}")
        if wrong:
            embed.add_field(name=say(lang, "fault"), value=translate(wrong, lang), inline=False)
        with literal():
            await interaction.followup.send(embed=embed, ephemeral=True)

    @group.command(name="close", description="Hide the server's channels from members who aren't verified.")
    @app_commands.checks.has_permissions(administrator=True)
    async def close(self, interaction: discord.Interaction) -> None:
        lang, guild, cfg = await self._lang(interaction), interaction.guild, await vf.load(self.bot.db, interaction.guild_id)
        wrong = vf.problem(guild, cfg)
        if wrong or not cfg["verify_enabled"]:
            with literal():
                await interaction.response.send_message(embed=note(translate(wrong, lang) if wrong else vf.say(lang, "off"), BAD), ephemeral=True)
            return
        view = Ask(interaction.user.id, lang)
        with literal():
            await interaction.response.send_message(embed=note(say(lang, "ask_close", channel=f"<#{cfg['verify_channel_id']}>", role=f"<@&{cfg['verify_role_id']}>"), INFO), view=view, ephemeral=True)
            await view.wait()
            if view.answer is None:
                await interaction.edit_original_response(embed=note(say(lang, "cancelled"), INFO), view=None)
                return
        await view.answer.response.defer()
        done, failed = await vf.close_channels(self.bot, guild, cfg)
        await self._result(interaction, lang, "closed", done, failed)

    @group.command(name="open", description="Undo /verify close.")
    @app_commands.checks.has_permissions(administrator=True)
    async def open(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        done, failed = await vf.open_channels(self.bot, interaction.guild, await vf.load(self.bot.db, interaction.guild_id))
        await self._result(interaction, await self._lang(interaction), "opened", done, failed)

    @staticmethod
    async def _result(interaction: discord.Interaction, lang: str, key: str, done: int, failed: int) -> None:
        with literal():
            await interaction.edit_original_response(embed=note(say(lang, key, n=done) + (f"\n{say(lang, 'failed', n=failed)}" if failed else ""), BAD if failed and not done else OK), view=None)


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(VerificationCog(bot))
