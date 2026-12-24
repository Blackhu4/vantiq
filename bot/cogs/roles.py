"""/role: give, take, temporary roles, many members at once, and creating, changing and deleting roles."""
from __future__ import annotations

import logging
import re
import time
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from bot.core.bot import CommunityBot
from bot.core.reply_language import literal
from bot.core.texts import speaker
from bot.core.utils import parse_duration
from bot.services.verification import POWERFUL

logger = logging.getLogger("bot.roles")
LONGEST = 365 * 86400
TEMP_LIMIT = 500                       # running temporary roles per server
OK, BAD, INFO = 0x57F287, 0xED4245, 0x5865F2

TEXT = {
    "managed": ("{role} belongs to a bot or to Discord, so it can't be given or changed.", "A(z) {role} rang egy boté vagy a Discordé, ezért nem kezelhető.", "{role} gehört einem Bot oder Discord und kann nicht verwaltet werden.", "{role} はボットまたは Discord のロールなので変更できません。"),
    "above_me": ("{role} is above my own role. Move my role higher in the server settings.", "A(z) {role} rang a bot rangja felett van. Húzd feljebb a bot rangját a szerver beállításaiban.", "{role} steht über meiner Rolle. Ziehe meine Rolle in den Servereinstellungen nach oben.", "{role} はボットのロールより上にあります。サーバー設定でボットのロールを上に移動してください。"),
    "above_you": ("{role} is not lower than your highest role, so you can't manage it.", "A(z) {role} rang nem alacsonyabb a te legmagasabb rangodnál, ezért nem kezelheted.", "{role} ist nicht niedriger als deine höchste Rolle, daher kannst du sie nicht verwalten.", "{role} はあなたの最上位ロールより下ではないため、管理できません。"),
    "no_right": ("I need the Manage Roles permission.", "Ehhez kell nekem a „Rangok kezelése” jog.", "Ich brauche das Recht „Rollen verwalten“.", "「ロールの管理」権限が必要です。"),
    "refused": ("Discord refused this: {why}", "A Discord ezt elutasította: {why}", "Discord hat das abgelehnt: {why}", "Discord に拒否されました：{why}"),
    "added": ("{member} now has {role}.", "{member} megkapta ezt a rangot: {role}.", "{member} hat jetzt {role}.", "{member} に {role} を付けました。"),
    "has": ("{member} already has {role}.", "{member} már megkapta ezt a rangot: {role}.", "{member} hat {role} schon.", "{member} はすでに {role} を持っています。"),
    "removed": ("{role} was taken from {member}.", "{member} már nem kapja ezt a rangot: {role}.", "{member} hat {role} nicht mehr.", "{member} から {role} を外しました。"),
    "hasnt": ("{member} doesn't have {role}.", "{member} tagnak nincs ilyen rangja: {role}.", "{member} hat {role} nicht.", "{member} は {role} を持っていません。"),
    "temp": ("{member} has {role} until {when}.", "{member} eddig kapta meg a(z) {role} rangot: {when}.", "{member} hat {role} bis {when}.", "{member} の {role} は {when} までです。"),
    "duration": ("Write the time like `30m`, `12h`, `7d` or `2w`. At most one year.", "Az időt így írd: `30m`, `12h`, `7d` vagy `2w`. Legfeljebb egy év lehet.", "Schreibe die Zeit so: `30m`, `12h`, `7d` oder `2w`. Höchstens ein Jahr.", "時間は `30m`、`12h`、`7d`、`2w` のように入力します。最長 1 年です。"),
    "temp_full": ("This server already has {n} temporary roles.", "Ezen a szerveren már {n} ideiglenes rang fut.", "Auf diesem Server laufen schon {n} zeitlich begrenzte Rollen.", "このサーバーにはすでに {n} 件の一時ロールがあります。"),
    "temp_title": ("⏳ Temporary roles", "⏳ Ideiglenes rangok", "⏳ Zeitlich begrenzte Rollen", "⏳ 一時ロール"),
    "none": ("There are none.", "Nincs egy sem.", "Es gibt keine.", "ありません。"),
    "more": ("and {n} more", "és még {n}", "und {n} weitere", "ほか {n} 件"),
    "powerful": ("{role} has moderator permissions, so it can't be given to many members at once.", "A(z) {role} rang moderátori jogot ad, ezért nem osztható ki egyszerre sok tagnak.", "{role} hat Moderatorrechte und kann nicht an viele Mitglieder auf einmal vergeben werden.", "{role} にはモデレーター権限があるため、一括で付与できません。"),
    "need_role": ("Choose the role whose members you mean (option `members_of`).", "Válaszd ki, melyik rang tagjairól van szó (`members_of`).", "Wähle die Rolle, deren Mitglieder du meinst (`members_of`).", "対象のロールを `members_of` で選んでください。"),
    "nobody": ("Nobody needs this change.", "Senkinél nem kell változtatni.", "Bei niemandem ist etwas zu ändern.", "変更が必要なメンバーはいません。"),
    "busy": ("Another role change is still running on this server.", "Ezen a szerveren még fut egy másik rangosztás.", "Auf diesem Server läuft noch eine andere Rollenänderung.", "このサーバーでは別のロール変更が進行中です。"),
    "ask_give": ("Give {role} to **{n}** members?", "Megkapja **{n}** tag ezt a rangot: {role}?", "{role} an **{n}** Mitglieder vergeben?", "**{n}** 人に {role} を付けますか？"),
    "ask_take": ("Take {role} from **{n}** members?", "Elveszed **{n}** tagtól ezt a rangot: {role}?", "{role} bei **{n}** Mitgliedern entfernen?", "**{n}** 人から {role} を外しますか？"),
    "ask_delete": ("Delete {role}? **{n}** members have it. This can't be undone.", "Törlöd ezt a rangot: {role}? **{n}** tagnak van meg. Nem vonható vissza.", "{role} löschen? **{n}** Mitglieder haben sie. Das kann nicht rückgängig gemacht werden.", "{role} を削除しますか？**{n}** 人が持っています。元に戻せません。"),
    "yes": ("Yes", "Igen", "Ja", "はい"),
    "cancel": ("Cancel", "Mégse", "Abbrechen", "キャンセル"),
    "stop": ("Stop", "Leállítás", "Stoppen", "停止"),
    "cancelled": ("Cancelled.", "Megszakítva.", "Abgebrochen.", "キャンセルしました。"),
    "working": ("Working: **{done} / {all}**", "Folyamatban: **{done} / {all}**", "Läuft: **{done} / {all}**", "処理中：**{done} / {all}**"),
    "finished": ("Done: **{done}** members changed.", "Kész: **{done}** tag rangja változott.", "Fertig: **{done}** Mitglieder geändert.", "完了：**{done}** 人を変更しました。"),
    "failed": ("Failed for {n}.", "{n} tagnál nem sikerült.", "Bei {n} fehlgeschlagen.", "{n} 人は失敗しました。"),
    "created": ("New role: {role}", "Új rang: {role}", "Neue Rolle: {role}", "新しいロール：{role}"),
    "edited": ("{role} was changed.", "A(z) {role} rang megváltozott.", "{role} wurde geändert.", "{role} を変更しました。"),
    "nothing": ("Set at least one thing to change.", "Adj meg legalább egy változtatást.", "Gib mindestens eine Änderung an.", "変更する項目を 1 つ以上指定してください。"),
    "deleted": ("The role **{name}** was deleted.", "A(z) **{name}** rang törölve.", "Die Rolle **{name}** wurde gelöscht.", "ロール **{name}** を削除しました。"),
    "color": ("Write the color like `#ff8800`.", "A színt így írd: `#ff8800`.", "Schreibe die Farbe so: `#ff8800`.", "色は `#ff8800` のように入力します。"),
    "members": ("Members", "Tagok", "Mitglieder", "メンバー"),
    "color_name": ("Color", "Szín", "Farbe", "色"),
    "position": ("Position", "Helye", "Position", "位置"),
    "created_at": ("Created", "Létrehozva", "Erstellt", "作成日"),
    "shown": ("Shown separately", "Külön látszik", "Getrennt angezeigt", "別に表示"),
    "mentionable": ("Can be mentioned", "Említhető", "Erwähnbar", "メンション可"),
    "rights": ("Moderator permissions", "Moderátori jogai", "Moderatorrechte", "モデレーター権限"),
    "no": ("No", "Nem", "Nein", "いいえ"),
}
say = speaker(TEXT)


def color_of(text: str) -> discord.Color | None:
    match = re.fullmatch(r"#?([0-9a-fA-F]{6})", text.strip())
    return discord.Color(int(match[1], 16)) if match else None


def problem(guild: discord.Guild, user: discord.Member, role: discord.Role, lang: str) -> str | None:
    """Why this member can't manage this role through the bot. The same rules as in Discord itself."""
    me = guild.me
    if role.is_default() or role.managed:
        return say(lang, "managed", role=role.mention)
    if not me.guild_permissions.manage_roles:
        return say(lang, "no_right")
    if role >= me.top_role:
        return say(lang, "above_me", role=role.mention)
    if guild.owner_id != user.id and role >= user.top_role:
        return say(lang, "above_you", role=role.mention)
    return None


def note(text: str, color: int = OK) -> discord.Embed:
    return discord.Embed(description=text[:4096], color=color)


class Ask(discord.ui.View):
    """Yes / Cancel for the person who ran the command."""

    def __init__(self, user_id: int, lang: str) -> None:
        super().__init__(timeout=60)
        self.user_id, self.answer = user_id, None
        self.yes.label, self.no.label = say(lang, "yes"), say(lang, "cancel")

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.user_id

    @discord.ui.button(style=discord.ButtonStyle.danger)
    async def yes(self, interaction: discord.Interaction, _button: discord.ui.Button) -> None:
        self.answer = interaction
        self.stop()

    @discord.ui.button(style=discord.ButtonStyle.secondary)
    async def no(self, interaction: discord.Interaction, _button: discord.ui.Button) -> None:
        self.stop()
        await interaction.response.defer()


class Halt(discord.ui.View):
    def __init__(self, user_id: int, lang: str) -> None:
        super().__init__(timeout=None)
        self.user_id, self.halted = user_id, False
        self.halt.label = say(lang, "stop")

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.user_id

    @discord.ui.button(style=discord.ButtonStyle.secondary)
    async def halt(self, interaction: discord.Interaction, _button: discord.ui.Button) -> None:
        self.halted = True
        await interaction.response.defer()


class RolesCog(commands.Cog, name="Rangok"):
    """Rangok kezelése parancsokkal, ideiglenes rangokkal együtt."""

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot
        self._running: set[int] = set()   # servers where a big change is running

    async def cog_load(self) -> None:
        self.expire.start()

    async def cog_unload(self) -> None:
        self.expire.cancel()

    # ---------------------------------------------------------------- helpers
    async def _start(self, interaction: discord.Interaction, role: discord.Role | None = None) -> str | None:
        """The language, or None when the command was refused and already answered."""
        guild, user = interaction.guild, interaction.user
        if guild is None or not isinstance(user, discord.Member):
            return None
        lang = await self.bot.db.get_language(guild.id)
        wrong = problem(guild, user, role, lang) if role else None if guild.me.guild_permissions.manage_roles else say(lang, "no_right")
        if wrong:
            await self._reply(interaction, wrong, BAD)
            return None
        return lang

    @staticmethod
    async def _reply(interaction: discord.Interaction, text: str, color: int = OK, **extra: Any) -> None:
        send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
        with literal():
            await send(embed=note(text, color), ephemeral=color == BAD, **extra)

    async def _try(self, interaction: discord.Interaction, lang: str, action: Any) -> bool:
        try:
            await action
            return True
        except discord.HTTPException as exc:
            await self._reply(interaction, say(lang, "refused", why=exc.text or str(exc)), BAD)
            return False

    # ---------------------------------------------------------------- one member
    role = app_commands.Group(name="role", description="Give, take, create and change roles.", guild_only=True,
                              default_permissions=discord.Permissions(manage_roles=True))

    @role.command(name="add", description="Give a member a role.")
    async def add(self, interaction: discord.Interaction, member: discord.Member, role: discord.Role) -> None:
        lang = await self._start(interaction, role)
        if lang is None:
            return
        if role in member.roles:
            await self._reply(interaction, say(lang, "has", member=member.mention, role=role.mention), INFO)
        elif await self._try(interaction, lang, member.add_roles(role, reason=f"/role add: {interaction.user}")):
            await self._reply(interaction, say(lang, "added", member=member.mention, role=role.mention))

    @role.command(name="remove", description="Take a role from a member.")
    async def remove(self, interaction: discord.Interaction, member: discord.Member, role: discord.Role) -> None:
        lang = await self._start(interaction, role)
        if lang is None:
            return
        await self.bot.db.delete_temp_role(member.guild.id, member.id, role.id)
        if role not in member.roles:
            await self._reply(interaction, say(lang, "hasnt", member=member.mention, role=role.mention), INFO)
        elif await self._try(interaction, lang, member.remove_roles(role, reason=f"/role remove: {interaction.user}")):
            await self._reply(interaction, say(lang, "removed", member=member.mention, role=role.mention))

    @role.command(name="temp", description="Give a member a role for some time.")
    @app_commands.describe(duration="For example 30m, 12h, 7d or 2w")
    async def temp(self, interaction: discord.Interaction, member: discord.Member, role: discord.Role, duration: str) -> None:
        lang = await self._start(interaction, role)
        if lang is None:
            return
        seconds = parse_duration(duration)
        if not seconds or not 60 <= seconds <= LONGEST:
            await self._reply(interaction, say(lang, "duration"), BAD)
            return
        gid, until = member.guild.id, int(time.time()) + seconds
        if len(await self.bot.db.list_temp_roles(gid)) >= TEMP_LIMIT:
            await self._reply(interaction, say(lang, "temp_full", n=TEMP_LIMIT), BAD)
            return
        if role in member.roles or await self._try(interaction, lang, member.add_roles(role, reason=f"/role temp {duration}: {interaction.user}")):
            await self.bot.db.save_temp_role(gid, member.id, role.id, until, interaction.user.id)
            await self._reply(interaction, say(lang, "temp", member=member.mention, role=role.mention, when=f"<t:{until}:f> (<t:{until}:R>)"))

    @role.command(name="templist", description="Every temporary role on this server.")
    async def templist(self, interaction: discord.Interaction) -> None:
        lang = await self._start(interaction)
        if lang is None:
            return
        rows = await self.bot.db.list_temp_roles(interaction.guild_id)
        lines = [f"<@{r['user_id']}> · <@&{r['role_id']}> · <t:{r['until']}:R>" for r in rows[:25]]
        if len(rows) > 25:
            lines.append(say(lang, "more", n=len(rows) - 25))
        with literal():
            await interaction.response.send_message(embed=discord.Embed(title=say(lang, "temp_title"), description="\n".join(lines) or say(lang, "none"), color=INFO))

    @tasks.loop(seconds=30)
    async def expire(self) -> None:
        for row in await self.bot.db.due_temp_roles(int(time.time())):
            guild = self.bot.get_guild(row["guild_id"])
            if guild is None or guild.unavailable:
                if time.time() - row["until"] > 7 * 86400:   # the bot left this server
                    await self.bot.db.delete_temp_role(row["guild_id"], row["user_id"], row["role_id"])
                continue
            member, role = guild.get_member(row["user_id"]), guild.get_role(row["role_id"])
            try:
                if member and role and role in member.roles:
                    await member.remove_roles(role, reason="Temporary role ended")
            except discord.HTTPException as exc:
                logger.warning("Ideiglenes rang nem vehető le (guild=%s, user=%s): %s", guild.id, row["user_id"], exc)
                if exc.status >= 500 and time.time() - row["until"] < 3600:
                    continue   # Discord has a problem: try again
            await self.bot.db.delete_temp_role(row["guild_id"], row["user_id"], row["role_id"])

    @expire.before_loop
    async def _before(self) -> None:
        try:
            await self.bot.wait_until_ready()
        except RuntimeError:
            pass

    # ---------------------------------------------------------------- many members
    @role.command(name="all", description="Give or take a role for many members at once.")
    @app_commands.describe(members_of="Only for “Members of a role”")
    @app_commands.choices(action=[app_commands.Choice(name="Give", value="give"), app_commands.Choice(name="Take", value="take")],
                          target=[app_commands.Choice(name="Everyone except bots", value="humans"), app_commands.Choice(name="Bots", value="bots"),
                                  app_commands.Choice(name="Members of a role", value="role")])
    async def everyone(self, interaction: discord.Interaction, action: str, role: discord.Role, target: str = "humans", members_of: discord.Role | None = None) -> None:
        lang = await self._start(interaction, role)
        if lang is None:
            return
        guild, give = interaction.guild, action == "give"
        if give and target != "bots" and role.permissions.value & POWERFUL.value:
            return await self._reply(interaction, say(lang, "powerful", role=role.mention), BAD)
        if target == "role" and members_of is None:
            return await self._reply(interaction, say(lang, "need_role"), BAD)
        if guild.id in self._running:
            return await self._reply(interaction, say(lang, "busy"), BAD)
        wanted = {"humans": lambda m: not m.bot, "bots": lambda m: m.bot, "role": lambda m: members_of in m.roles}[target]
        await self.bot.load_members(guild)
        people = [m for m in guild.members if wanted(m) and (role in m.roles) != give]
        if not people:
            return await self._reply(interaction, say(lang, "nobody"), INFO)
        answer = await self._ask(interaction, lang, say(lang, f"ask_{action}", role=role.mention, n=len(people)))
        if answer is None:
            return
        if guild.id in self._running:
            return await self._reply(answer, say(lang, "busy"), BAD)
        self._running.add(guild.id)
        try:
            await self._change(answer, lang, people, role, give)
        finally:
            self._running.discard(guild.id)

    async def _ask(self, interaction: discord.Interaction, lang: str, question: str) -> discord.Interaction | None:
        view = Ask(interaction.user.id, lang)
        with literal():
            await interaction.response.send_message(embed=note(question, INFO), view=view)
            await view.wait()
            if view.answer is None:
                await interaction.edit_original_response(embed=note(say(lang, "cancelled"), INFO), view=None)
        return view.answer

    async def _change(self, interaction: discord.Interaction, lang: str, people: list[discord.Member], role: discord.Role, give: bool) -> None:
        view, done, failed, shown = Halt(interaction.user.id, lang), 0, 0, time.monotonic()
        started = shown
        with literal():
            await interaction.response.edit_message(embed=note(say(lang, "working", done=0, all=len(people)), INFO), view=view)
        for member in people:
            if view.halted or role not in member.guild.roles:
                break
            try:
                await (member.add_roles if give else member.remove_roles)(role, reason=f"/role all: {interaction.user}")
                done += 1
            except discord.Forbidden:   # the role order changed meanwhile: nothing more will work
                failed = len(people) - done
                break
            except discord.HTTPException:
                failed += 1
            if time.monotonic() - shown > 5:
                shown = time.monotonic()
                await self._show(interaction, say(lang, "working", done=done + failed, all=len(people)), view, started)
        text = say(lang, "finished", done=done) + (f"\n{say(lang, 'failed', n=failed)}" if failed else "")
        view.stop()
        await self._show(interaction, text, None, started, OK if done else BAD)

    @staticmethod
    async def _show(interaction: discord.Interaction, text: str, view: discord.ui.View | None, started: float, color: int = INFO) -> None:
        """An interaction can be edited for 15 minutes. After that the result is a normal message."""
        with literal():
            try:
                if time.monotonic() - started < 800:
                    await interaction.edit_original_response(embed=note(text, color), view=view)
                elif view is None and interaction.channel is not None:
                    await interaction.channel.send(embed=note(text, color))   # type: ignore[union-attr]
            except discord.HTTPException as exc:
                logger.debug("Rangosztás állapota nem frissíthető: %s", exc)

    # ---------------------------------------------------------------- roles themselves
    @role.command(name="create", description="Create a new role without permissions.")
    @app_commands.describe(color="For example #ff8800", separate="Show its members separately", mentionable="Everyone can mention it")
    async def create(self, interaction: discord.Interaction, name: app_commands.Range[str, 1, 100], color: str | None = None,
                     separate: bool = False, mentionable: bool = False) -> None:
        lang = await self._start(interaction)
        if lang is None:
            return
        paint = color_of(color) if color else discord.Color.default()
        if paint is None:
            return await self._reply(interaction, say(lang, "color"), BAD)
        try:
            role = await interaction.guild.create_role(name=name, color=paint, hoist=separate, mentionable=mentionable, permissions=discord.Permissions.none(),
                                                       reason=f"/role create: {interaction.user}")
        except discord.HTTPException as exc:
            return await self._reply(interaction, say(lang, "refused", why=exc.text or str(exc)), BAD)
        await self._reply(interaction, say(lang, "created", role=role.mention))

    @role.command(name="edit", description="Change the name, color or display of a role.")
    @app_commands.describe(name="New name", color="For example #ff8800", separate="Show its members separately", mentionable="Everyone can mention it")
    async def edit(self, interaction: discord.Interaction, role: discord.Role, name: app_commands.Range[str, 1, 100] | None = None, color: str | None = None,
                   separate: bool | None = None, mentionable: bool | None = None) -> None:
        lang = await self._start(interaction, role)
        if lang is None:
            return
        paint = color_of(color) if color else None
        if color and paint is None:
            return await self._reply(interaction, say(lang, "color"), BAD)
        new = {k: v for k, v in (("name", name), ("color", paint), ("hoist", separate), ("mentionable", mentionable)) if v is not None}
        if not new:
            return await self._reply(interaction, say(lang, "nothing"), BAD)
        if await self._try(interaction, lang, role.edit(**new, reason=f"/role edit: {interaction.user}")):
            await self._reply(interaction, say(lang, "edited", role=role.mention))

    @role.command(name="delete", description="Delete a role.")
    async def delete(self, interaction: discord.Interaction, role: discord.Role) -> None:
        lang = await self._start(interaction, role)
        if lang is None:
            return
        answer = await self._ask(interaction, lang, say(lang, "ask_delete", role=role.mention, n=len(role.members)))
        if answer is None:
            return
        name = discord.utils.escape_markdown(role.name)
        try:
            await role.delete(reason=f"/role delete: {interaction.user}")
            text, color = say(lang, "deleted", name=name), OK
        except discord.HTTPException as exc:
            text, color = say(lang, "refused", why=exc.text or str(exc)), BAD
        with literal():
            await answer.response.edit_message(embed=note(text, color), view=None)

    @role.command(name="info", description="Details of a role.")
    async def info(self, interaction: discord.Interaction, role: discord.Role) -> None:
        lang = await self.bot.db.get_language(interaction.guild_id)
        flag = lambda on: say(lang, "yes" if on else "no")   # noqa: E731
        strong = [name.replace("_", " ").title() for name, on in role.permissions if on and getattr(POWERFUL, name)]
        embed = discord.Embed(title=role.name, color=role.color if role.color.value else INFO)
        for key, value in (("members", f"{len(role.members):,}"), ("color_name", str(role.color)), ("position", str(role.position)), ("created_at", f"<t:{int(role.created_at.timestamp())}:D>"),
                           ("shown", flag(role.hoist)), ("mentionable", flag(role.mentionable))):
            embed.add_field(name=say(lang, key), value=value)
        embed.add_field(name=say(lang, "rights"), value=", ".join(strong)[:1024] or say(lang, "none"), inline=False)
        embed.set_footer(text=f"ID: {role.id}")
        with literal():
            await interaction.response.send_message(embed=embed)

    @role.command(name="members", description="Who has a role.")
    async def members(self, interaction: discord.Interaction, role: discord.Role) -> None:
        lang = await self.bot.db.get_language(interaction.guild_id)
        people = sorted(role.members, key=lambda m: m.display_name.lower())
        text = "\n".join(f"{m.mention} · {discord.utils.escape_markdown(m.display_name)}" for m in people[:30])
        if len(people) > 30:
            text += "\n" + say(lang, "more", n=len(people) - 30)
        with literal():
            await interaction.response.send_message(embed=discord.Embed(title=f"{role.name} ({len(people):,})"[:256], description=text or say(lang, "none"),
                                                                        color=role.color if role.color.value else INFO))


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(RolesCog(bot))
