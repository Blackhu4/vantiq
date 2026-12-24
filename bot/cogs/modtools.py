"""More for moderators: bans that end by themselves, softban, mass ban, voice tools, hiding channels and Discord's AutoMod."""
from __future__ import annotations

import logging
import re
import time
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from bot.core.bot import CommunityBot
from bot.core.checks import can_moderate
from bot.core.reply_language import literal, translate
from bot.core.texts import speaker
from bot.core.utils import change_rules, parse_duration
from bot.services import native_automod as na
from config import Config

logger = logging.getLogger("bot.moderation")
NO_PING = discord.AllowedMentions.none()
TEXT = speaker({
    "time": ("Write a time like `30m`, `12h`, `7d` or `4w` (at most one year).", "Írj egy időt, például `30m`, `12h`, `7d` vagy `4w` (legfeljebb egy év).", "Schreibe eine Zeit wie `30m`, `12h`, `7d` oder `4w` (höchstens ein Jahr).", "`30m`、`12h`、`7d`、`4w` のように入力してください（最長1年）。"),
    "tempban": ("**{who}** is banned until <t:{at}:f>. (Case #{case})", "**{who}** kitiltva eddig: <t:{at}:f>. (Case #{case})", "**{who}** ist bis <t:{at}:f> gebannt. (Fall #{case})", "**{who}** を <t:{at}:f> まで BAN しました。（ケース #{case}）"),
    "softban": ("**{who}** was removed and the messages of the last day were deleted. They may join again. (Case #{case})", "**{who}** eltávolítva, az elmúlt nap üzenetei törölve. Újra beléphet. (Case #{case})",
                "**{who}** wurde entfernt, die Nachrichten des letzten Tages sind gelöscht. Ein neuer Beitritt ist möglich. (Fall #{case})", "**{who}** を退出させ、過去1日のメッセージを削除しました。再参加は可能です。（ケース #{case}）"),
    "failed": ("Discord refused that. Check my role and my permissions.", "A Discord ezt elutasította. Ellenőrizd a rangomat és a jogaimat.", "Discord hat das abgelehnt. Prüfe meine Rolle und meine Rechte.", "Discord に拒否されました。ボットのロールと権限を確認してください。"),
    "ids": ("Write member IDs or mentions, separated by spaces (at most 50).", "Írj tag ID-kat vagy említéseket szóközzel elválasztva (legfeljebb 50).", "Schreibe Mitglieder-IDs oder Erwähnungen, getrennt durch Leerzeichen (höchstens 50).", "メンバーIDまたはメンションをスペース区切りで入力してください（最大50）。"),
    "massban": ("{n} banned, {skip} skipped.", "{n} kitiltva, {skip} kihagyva.", "{n} gebannt, {skip} übersprungen.", "{n} 人を BAN、{skip} 人をスキップしました。"),
    "novoice": ("{who} isn't in a voice channel.", "{who} nincs hangcsatornában.", "{who} ist in keinem Sprachkanal.", "{who} はボイスチャンネルにいません。"),
    "voicekick": ("{who} was disconnected.", "{who} lecsatlakoztatva.", "{who} wurde getrennt.", "{who} を切断しました。"),
    "voicemove": ("{who} is now in {channel}.", "{who} mostantól itt van: {channel}.", "{who} ist jetzt in {channel}.", "{who} を {channel} に移動しました。"),
    "hidden": ("Members can't see {channel} any more.", "A tagok mostantól nem látják: {channel}.", "Mitglieder sehen {channel} nicht mehr.", "{channel} をメンバーから非表示にしました。"),
    "shown": ("Members can see {channel} again.", "A tagok újra látják: {channel}.", "Mitglieder sehen {channel} wieder.", "{channel} を再び表示しました。"),
    "all_on": ("{n} channels are locked.", "{n} csatorna lezárva.", "{n} Kanäle sind gesperrt.", "{n} 個のチャンネルをロックしました。"), "all_off": ("{n} channels are open again.", "{n} csatorna újra nyitva.", "{n} Kanäle sind wieder offen.", "{n} 個のチャンネルのロックを解除しました。"),
    "rule_on": ("**{name}** is on. Discord checks messages before anybody can read them.", "**{name}** bekapcsolva. A Discord az üzeneteket még azelőtt ellenőrzi, hogy bárki elolvashatná.", "**{name}** ist an. Discord prüft Nachrichten, bevor sie jemand lesen kann.", "**{name}** を有効にしました。メッセージは表示前に Discord が確認します。"),
    "rule_off": ("**{name}** is off.", "**{name}** kikapcsolva.", "**{name}** ist aus.", "**{name}** を無効にしました。"),
    "status": ("Rules in Discord's AutoMod", "Szabályok a Discord AutoModban", "Regeln in Discords AutoMod", "Discord AutoMod のルール"),
    "status_foot": ("Change them with /automod setup.", "Módosítás: /automod setup", "Ändern mit /automod setup.", "/automod setup で変更できます。"),
})
RULES = {   # names of the rules in every language
    "invites": ("Invite filter", "Meghívó szűrő", "Einladungsfilter", "招待フィルター"), "links": ("Link filter", "Link szűrő", "Linkfilter", "リンクフィルター"), "words": ("Word filter", "Tiltott szavak", "Wortfilter", "単語フィルター"),
    "spam": ("Spam filter", "Spam szűrő", "Spamfilter", "スパムフィルター"), "mentions": ("Mention filter", "Említés szűrő", "Erwähnungsfilter", "メンションフィルター"), "preset": ("Bad language", "Trágár szavak", "Schimpfwörter", "不適切な言葉"),
}
AT = {"en": 0, "hu": 1, "de": 2, "ja": 3}
YEAR = 365 * 86400


class ModToolsCog(commands.Cog, name="Moderációs eszközök"):
    """Ideiglenes kitiltás, tömeges kitiltás, hangcsatorna és Discord AutoMod."""

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        self.unban_expired.start()

    async def cog_unload(self) -> None:
        self.unban_expired.cancel()

    async def say(self, i: discord.Interaction, text: str, bad: bool = False) -> None:
        send = i.followup.send if i.response.is_done() else i.response.send_message
        with literal():
            await send(embed=discord.Embed(description=text, color=Config.COLOR_ERROR if bad else Config.COLOR_SUCCESS), ephemeral=True, allowed_mentions=NO_PING)

    async def _lang(self, i: discord.Interaction) -> str:
        return await self.bot.db.get_language(i.guild_id)

    async def _record(self, i: discord.Interaction, who: Any, action: str, reason: str, duration: str | None = None) -> int:
        case = await self.bot.db.create_mod_case(guild_id=i.guild_id, user_id=who.id, moderator_id=i.user.id, action=action, reason=reason)
        cog = self.bot.get_cog("Moderáció")
        if cog is not None:
            await cog._log_mod_action(i.guild, case, action, who, i.user, reason, duration)
        return case

    async def _may(self, i: discord.Interaction, member: discord.Member, lang: str) -> bool:
        ok, why = can_moderate(i, member)
        if not ok:
            await self.say(i, "❌ " + translate(why, lang), True)
        return ok

    @tasks.loop(minutes=1)
    async def unban_expired(self) -> None:
        for row in await self.bot.db.fetch_all("SELECT * FROM temp_bans WHERE until <= ?", (int(time.time()),)):
            guild = self.bot.get_guild(row["guild_id"])
            if guild is None or guild.unavailable:
                if row["until"] < time.time() - 30 * 86400:
                    await self.bot.db.execute("DELETE FROM temp_bans WHERE guild_id = ? AND user_id = ?", (row["guild_id"], row["user_id"]))
                continue
            try:
                await guild.unban(discord.Object(row["user_id"]), reason="Temporary ban is over")
            except discord.NotFound:
                pass
            except discord.Forbidden:
                logger.warning("Lejárt kitiltás nem oldható fel (guild=%d): hiányzó jog", guild.id)
            except discord.HTTPException:
                continue   # next minute
            await self.bot.db.execute("DELETE FROM temp_bans WHERE guild_id = ? AND user_id = ?", (guild.id, row["user_id"]))

    @unban_expired.before_loop
    async def _ready(self) -> None:
        try:
            await self.bot.wait_until_ready()
        except RuntimeError:
            pass

    # ---------------------------------------------------------------- /mod
    @app_commands.command(name="tempban", description="Ban a member for some time.")
    @app_commands.describe(member="Who?", duration="For example 12h, 7d or 4w", reason="Why?")
    @app_commands.default_permissions(ban_members=True)
    @app_commands.guild_only()
    async def tempban(self, interaction: discord.Interaction, member: discord.Member, duration: str, reason: app_commands.Range[str, 1, 400] = "-") -> None:
        lang, seconds = await self._lang(interaction), parse_duration(duration)
        if not seconds or not 60 <= seconds <= YEAR:
            await self.say(interaction, TEXT(lang, "time"), True)
            return
        if not await self._may(interaction, member, lang):
            return
        await interaction.response.defer(ephemeral=True)
        until = int(time.time()) + seconds
        # Written down first: a ban that is never lifted would be worse than an entry without a ban.
        await self.bot.db.execute("INSERT INTO temp_bans (guild_id, user_id, until) VALUES (?, ?, ?) ON CONFLICT(guild_id, user_id) DO UPDATE SET until = excluded.until", (interaction.guild_id, member.id, until))
        try:
            await member.ban(reason=f"{interaction.user} ({duration}): {reason}"[:512], delete_message_seconds=0)
        except discord.HTTPException:
            await self.bot.db.execute("DELETE FROM temp_bans WHERE guild_id = ? AND user_id = ?", (interaction.guild_id, member.id))
            await self.say(interaction, TEXT(lang, "failed"), True)
            return
        case = await self._record(interaction, member, "Tempban", reason, duration)
        await self.say(interaction, TEXT(lang, "tempban", who=member, at=until, case=case))

    @app_commands.command(name="softban", description="Remove a member and their messages of the last day, without a lasting ban.")
    @app_commands.describe(member="Who?", reason="Why?")
    @app_commands.default_permissions(ban_members=True)
    @app_commands.guild_only()
    async def softban(self, interaction: discord.Interaction, member: discord.Member, reason: app_commands.Range[str, 1, 400] = "-") -> None:
        lang = await self._lang(interaction)
        if not await self._may(interaction, member, lang):
            return
        await interaction.response.defer(ephemeral=True)
        try:
            await member.ban(reason=f"{interaction.user} (softban): {reason}"[:512], delete_message_seconds=86400)
            await interaction.guild.unban(member, reason="Softban")
        except discord.HTTPException:
            await self.say(interaction, TEXT(lang, "failed"), True)
            return
        await self.say(interaction, TEXT(lang, "softban", who=member, case=await self._record(interaction, member, "Softban", reason)))

    @app_commands.command(name="massban", description="Ban up to 50 accounts at once, also ones that already left.")
    @app_commands.describe(users="IDs or mentions, separated by spaces", reason="Why?")
    @app_commands.default_permissions(ban_members=True, manage_guild=True)
    @app_commands.guild_only()
    async def massban(self, interaction: discord.Interaction, users: str, reason: app_commands.Range[str, 1, 400] = "-") -> None:
        lang, guild = await self._lang(interaction), interaction.guild
        ids = list(dict.fromkeys(int(x) for x in re.findall(r"\d{16,20}", users)))
        if not ids or len(ids) > 50:
            await self.say(interaction, TEXT(lang, "ids"), True)
            return
        await interaction.response.defer(ephemeral=True)
        done = 0
        for uid in ids:
            member = guild.get_member(uid)
            if uid == guild.owner_id or uid == guild.me.id or uid == interaction.user.id or member is not None and not can_moderate(interaction, member)[0]:
                continue
            try:
                await guild.ban(discord.Object(uid), reason=f"{interaction.user} (massban): {reason}"[:512], delete_message_seconds=3600)
            except discord.HTTPException:
                continue
            done += 1
            await self.bot.db.create_mod_case(guild_id=guild.id, user_id=uid, moderator_id=interaction.user.id, action="Ban", reason=reason)
        await self.say(interaction, TEXT(lang, "massban", n=done, skip=len(ids) - done), not done)

    @app_commands.command(name="voicekick", description="Disconnect a member from voice.")
    @app_commands.describe(member="Who?")
    @app_commands.default_permissions(move_members=True)
    @app_commands.guild_only()
    async def voicekick(self, interaction: discord.Interaction, member: discord.Member) -> None:
        await self._voice(interaction, member, None)

    @app_commands.command(name="voicemove", description="Move a member to another voice channel.")
    @app_commands.describe(member="Who?", channel="Where to?")
    @app_commands.default_permissions(move_members=True)
    @app_commands.guild_only()
    async def voicemove(self, interaction: discord.Interaction, member: discord.Member, channel: discord.VoiceChannel) -> None:
        await self._voice(interaction, member, channel)

    async def _voice(self, i: discord.Interaction, member: discord.Member, channel: discord.VoiceChannel | None) -> None:
        lang = await self._lang(i)
        if member.id != i.user.id and not await self._may(i, member, lang):
            return
        if member.voice is None:
            await self.say(i, TEXT(lang, "novoice", who=member.mention), True)
            return
        try:
            await member.move_to(channel, reason=str(i.user))
        except discord.HTTPException:
            await self.say(i, TEXT(lang, "failed"), True)
            return
        await self.say(i, TEXT(lang, "voicemove", who=member.mention, channel=channel.mention) if channel else TEXT(lang, "voicekick", who=member.mention))

    # ---------------------------------------------------------------- /channel
    async def _set(self, i: discord.Interaction, channel: Any, **change: bool | None) -> bool:
        """Changes only the named permissions of @everyone; everything else on the channel stays."""
        try:
            await change_rules(channel, i.guild.default_role, str(i.user), **change)
        except discord.HTTPException:
            return False
        return True

    @app_commands.command(name="hide", description="Hide this channel from members.")
    @app_commands.default_permissions(manage_channels=True)
    @app_commands.guild_only()
    async def hide(self, interaction: discord.Interaction) -> None:
        lang, ok = await self._lang(interaction), await self._set(interaction, interaction.channel, view_channel=False)
        await self.say(interaction, TEXT(lang, "hidden", channel=interaction.channel.mention) if ok else TEXT(lang, "failed"), not ok)

    @app_commands.command(name="show", description="Show a hidden channel again.")
    @app_commands.default_permissions(manage_channels=True)
    @app_commands.guild_only()
    async def show(self, interaction: discord.Interaction) -> None:
        lang, ok = await self._lang(interaction), await self._set(interaction, interaction.channel, view_channel=None)
        await self.say(interaction, TEXT(lang, "shown", channel=interaction.channel.mention) if ok else TEXT(lang, "failed"), not ok)

    @app_commands.command(name="lockall", description="Lock or open every text channel that members can write in.")
    @app_commands.describe(locked="Yes = lock, no = open what was locked this way")
    @app_commands.default_permissions(manage_channels=True, manage_guild=True)
    @app_commands.guild_only()
    async def lockall(self, interaction: discord.Interaction, locked: bool) -> None:
        lang, guild = await self._lang(interaction), interaction.guild
        await interaction.response.defer(ephemeral=True)
        name, done = f"lockall:{guild.id}", 0
        if locked:
            before = (await self.bot.db.get_state(name) or {}).get("channels") or {}
            for channel in guild.text_channels:
                rule = channel.overwrites_for(guild.default_role).send_messages
                if str(channel.id) in before or not channel.permissions_for(guild.default_role).send_messages:
                    continue
                if await self._set(interaction, channel, send_messages=False):
                    before[str(channel.id)] = rule
                    done += 1
            await self.bot.db.set_state(name, {"channels": before})
        else:
            left = {}
            for cid, rule in ((await self.bot.db.get_state(name) or {}).get("channels") or {}).items():
                channel = guild.get_channel(int(cid))
                if channel is None:
                    continue
                if await self._set(interaction, channel, send_messages=rule):
                    done += 1
                else:
                    left[cid] = rule
            await self.bot.db.set_state(name, {"channels": left})
        await self.say(interaction, TEXT(lang, "all_on" if locked else "all_off", n=done))

    # ---------------------------------------------------------------- /automod setup, /automod status
    @app_commands.command(name="nativesetup", description="Set up a rule in Discord's own AutoMod.")
    @app_commands.describe(rule="What should be blocked?", enabled="On or off", words="Only for the word filter: words, separated by commas", mentions="Only for the mention filter: how many are allowed?",
                           timeout="Minutes of timeout for the member (0 = none)", alert="Channel for alerts")
    @app_commands.choices(rule=[app_commands.Choice(name=v[0], value=k) for k, v in RULES.items()])
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.guild_only()
    async def nativesetup(self, interaction: discord.Interaction, rule: str, enabled: bool = True, words: str | None = None, mentions: app_commands.Range[int, 1, 50] | None = None,
                          timeout: app_commands.Range[int, 0, 40320] | None = None, alert: discord.TextChannel | None = None) -> None:
        lang = await self._lang(interaction)
        await interaction.response.defer(ephemeral=True)
        try:
            old = na.state(rule, (await na.fetch(interaction.guild)).get(rule))
            await na.save(interaction.guild, rule, {**old, "on": enabled, "words": words if words is not None else old["words"], "limit": mentions or old["limit"],
                                                    "timeout": old["timeout"] if timeout is None else timeout, "alert": str(alert.id) if alert else old["alert"]}, by=str(interaction.user))
        except (na.AutoModError, discord.HTTPException) as exc:
            await self.say(interaction, "❌ " + translate(str(exc) if isinstance(exc, na.AutoModError) else na.PROBLEMS["failed"], lang), True)
            return
        await self.say(interaction, TEXT(lang, "rule_on" if enabled else "rule_off", name=RULES[rule][AT.get(lang, 0)]))

    @app_commands.command(name="nativestatus", description="Which AutoMod rules run in Discord itself.")
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.guild_only()
    async def nativestatus(self, interaction: discord.Interaction) -> None:
        lang = await self._lang(interaction)
        await interaction.response.defer(ephemeral=True)
        try:
            rules = await na.fetch(interaction.guild)
        except (na.AutoModError, discord.HTTPException) as exc:
            await self.say(interaction, "❌ " + translate(str(exc) if isinstance(exc, na.AutoModError) else na.PROBLEMS["rights"], lang), True)
            return
        lines = [f"{'🟢' if k in rules and rules[k].enabled else '⚪'} {names[AT.get(lang, 0)]}" for k, names in RULES.items()]
        await self.say(interaction, f"**{TEXT(lang, 'status')}**\n" + "\n".join(lines) + f"\n\n-# {TEXT(lang, 'status_foot')}")


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(ModToolsCog(bot))
