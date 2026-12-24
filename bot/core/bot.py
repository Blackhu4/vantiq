"""
Main Custom Discord Bot Class extending commands.AutoShardedBot.
Handles initialization, lifecycle management, cog loading, and graceful shutdown.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any
from pathlib import Path
import aiohttp
import discord
from discord.ext import commands

from config import Config
from bot.core.database import Database
from bot.core.errors import handle_app_command_error
from bot.core.i18n import CommandTranslator
from bot.core.command_catalog import command_allowed, DEVELOPER_NAMES
from bot.core.guild_commands import CommandLanguages
from bot.services import app_icons, custom_commands
from bot.core import command_layout, everywhere, fake_permissions, features, reply_language

logger = logging.getLogger("bot.core")


SERVER_COMMAND = {
    "en": "This command only works on a server where I am a member.", "hu": "Ez a parancs csak olyan szerveren működik, ahol én is tag vagyok.",
    "de": "Dieser Befehl geht nur auf einem Server, auf dem ich Mitglied bin.", "ja": "このコマンドは、私が参加しているサーバーでのみ使えます。",
}


class GuildCommandTree(discord.app_commands.CommandTree):
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not isinstance(interaction.data, dict):
            return True
        name = interaction.data.get("name", "")
        if name in DEVELOPER_NAMES:
            # Developer command permission checks are enforced by the decorators.
            return True
        states = interaction.client.features
        if interaction.user.id in states.blocked_users:
            await self._refuse(interaction, features.BLOCKED)
            return False
        if interaction.type is discord.InteractionType.application_command and interaction.guild_id:
            stop = states.refuse(interaction, "customcommands")
            if stop is None and await custom_commands.run(interaction):
                return False   # answered: it was one of the server's own commands
        stop = states.refuse(interaction, features.feature_of(interaction.command))
        if stop is not None:
            await self._refuse(interaction, {code: states.text(stop, code) for code in features.LANGS})
            return False
        missing = interaction.client.fake_permissions.check(interaction)
        if missing:   # with fake permissions Discord shows every command, so the bot has to say no
            if interaction.type is discord.InteractionType.autocomplete:
                return False
            lang = await interaction.client.db.get_language(interaction.guild_id)
            wanted = ", ".join(n for n, on in discord.Permissions(missing) if on).replace("_", " ").title()
            msg = {"hu": f"❌ Ehhez a parancshoz nincs jogod. Hiányzik: **{wanted}**", "de": f"❌ Dir fehlt das Recht für diesen Befehl: **{wanted}**",
                   "ja": f"❌ このコマンドを使う権限がありません: **{wanted}**"}.get(lang, f"❌ You are not allowed to use this command. Missing: **{wanted}**")
            with reply_language.literal():
                await interaction.response.send_message(msg, ephemeral=True)
            return False
        if everywhere.personal(interaction):
            command = interaction.command
            if interaction.type is discord.InteractionType.application_command and command and not everywhere.works(command.qualified_name):
                await self._refuse(interaction, SERVER_COMMAND)
                return False
            return True
        options = interaction.data.get("options") or []
        while options and options[0].get("type") in (1, 2):
            option = options[0]
            name += " " + option.get("name", "")
            options = option.get("options") or []
        if not name:
            return True
        db = interaction.client.db
        settings = await db.get_guild_settings(interaction.guild_id)
        if command_allowed(name, interaction.channel_id, settings):
            return True
        lang = await db.get_language(interaction.guild_id)
        msg = ("This command is disabled or unavailable in this channel."
               if lang != "hu" else "Ez a parancs le van tiltva, vagy ebben a csatornában nem használható.")
        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)
        return False


    @staticmethod
    async def _refuse(interaction: discord.Interaction, texts: dict[str, str]) -> None:
        if interaction.type is discord.InteractionType.autocomplete:
            return
        lang = await interaction.client.db.get_language(interaction.guild_id)
        with reply_language.literal():
            await interaction.response.send_message(texts.get(lang, texts["en"]), ephemeral=True)


class CommunityBot(commands.AutoShardedBot):
    """Production-ready asynchronous multi-guild Discord Bot."""

    def __init__(self) -> None:
        intents = discord.Intents.default()
        intents.members = True
        intents.message_content = True
        intents.guilds = True
        intents.voice_states = True
        intents.reactions = True
        intents.moderation = True   # ban / unban / timeout events

        sharding = {"shard_count": Config.SHARD_COUNT} if Config.SHARD_COUNT else {}
        # Discord sends every server right after the login. The full member lists take minutes on big bots, so they are
        # fetched in the background (load_members) and the bot answers in the meantime.
        lazy = {} if Config.is_custom_instance() else {"chunk_guilds_at_startup": False}
        super().__init__(
            **sharding,
            **lazy,
            command_prefix=(),   # slash commands only: on_message below never looks for text commands
            tree_cls=GuildCommandTree,
            intents=intents,
            help_command=None,  # We implement custom /help slash command
            # Nothing the bot repeats can ping a whole server. Messages that are meant to (alerts, giveaways…) say so themselves.
            allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True, replied_user=True),
        )

        self.db = Database(Config.DATABASE_PATH, Config.DATABASE_URL, Config.DATABASE_NAME)
        self.session: aiohttp.ClientSession | None = None
        self.start_time: datetime = datetime.now(timezone.utc)
        reply_language.install()
        self.command_languages = CommandLanguages(self)
        fake_permissions.install()
        self.fake_permissions = fake_permissions.FakePermissions(self)
        self.features = features.FeatureStates(self)
        self.members_loaded: set[int] = set()   # servers whose member list is complete, or as complete as Discord gave it
        self._member_jobs: dict[int, asyncio.Task[None]] = {}
        self._member_gate = asyncio.Semaphore(4)
        self._shards_at_once, self._shards_seen = 1, set()
        self._synced: bool = False  # Guard: on_ready csak egyszer fusson le (AutoShardedBot többször triggereli)
        self._registered_persistent_views: set[str] = set()
        self._dynamic_role_items_registered = False

    # ------------------------------------------------------------------ fast start
    async def _read_start_limit(self) -> None:
        """How many shards may log in together. More shards than Discord asks for only make the start slower."""
        if Config.is_custom_instance():
            return
        try:
            wanted, _, limit = await self.http.get_bot_gateway()
            self._shards_at_once = max(1, int(limit.get("max_concurrency") or 1))
        except (discord.HTTPException, discord.GatewayNotFound, AttributeError, TypeError, ValueError):
            return
        if Config.SHARD_COUNT and Config.SHARD_COUNT > wanted:
            logger.warning("SHARD_COUNT=%d, de a Discord szerint %d shard elég. Minden további shard kb. 5 másodperccel lassítja az indulást: hagyd üresen a .env fájlban.", Config.SHARD_COUNT, wanted)

    async def before_identify_hook(self, shard_id: int | None, *, initial: bool = False) -> None:
        """discord.py waits 5 seconds before every shard. Discord only asks for that between groups of max_concurrency."""
        first = shard_id is not None and shard_id not in self._shards_seen
        if first:
            self._shards_seen.add(shard_id)
            if shard_id % self._shards_at_once:
                return
        await super().before_identify_hook(shard_id, initial=initial)

    def has_members(self, guild: discord.Guild) -> bool:
        """False while the member list is still on its way: counting now would give a wrong number."""
        return guild.id in self.members_loaded or guild.chunked or Config.is_custom_instance()

    async def load_members(self, guild: discord.Guild, wait: float = 60) -> None:
        """The full member list, once. Several callers share one request."""
        if self.has_members(guild):
            return
        job = self._member_jobs.get(guild.id)
        if job is None:
            job = self._member_jobs[guild.id] = asyncio.create_task(self._fetch_members(guild))
            job.add_done_callback(lambda _: self._member_jobs.pop(guild.id, None))
        try:
            await asyncio.wait_for(asyncio.shield(job), wait)
        except asyncio.TimeoutError:
            logger.warning("A taglista még nem teljes (guild=%s).", guild.id)

    async def _fetch_members(self, guild: discord.Guild) -> None:
        async with self._member_gate:
            try:
                await asyncio.wait_for(guild.chunk(), 120)
            except (asyncio.TimeoutError, discord.ClientException, discord.HTTPException) as exc:
                logger.warning("A taglista nem tölthető be (guild=%s): %s", guild.id, type(exc).__name__)
            self.members_loaded.add(guild.id)

    async def on_shard_ready(self, shard_id: int) -> None:
        """Also after a new login of a shard, which starts with empty member lists."""
        if Config.is_custom_instance():
            return
        guilds = sorted((g for g in self.guilds if g.shard_id == shard_id), key=lambda g: g.member_count or 0)
        self.members_loaded.difference_update(g.id for g in guilds if not g.chunked)
        await asyncio.gather(*(self.load_members(g, 180) for g in guilds))
        logger.info("Shard #%s: %d szerver taglistája betöltve.", shard_id, len(guilds))

    async def on_message(self, message: discord.Message) -> None:
        # Slash commands only: never dispatch text messages to commands.Bot.process_commands.
        # Listener decorators in individual cogs still receive on_message events.
        return

    async def add_cog(self, cog: commands.Cog, /, **options: Any) -> None:
        """Every module's commands move to their final names right away: Discord's limit of 100 counts at any moment."""
        await super().add_cog(cog, **options)
        command_layout.arrange(self.tree)

    async def setup_hook(self) -> None:
        """Executed before the bot establishes a connection to Discord gateway."""
        logger.info("Bot setup folyamat megkezdése...")

        # 1. Connect and initialize Database
        await self.db.connect()
        await self.fake_permissions.load()
        await self.features.load()
        features.gate_components(self)

        await self._read_start_limit()

        # 2. Initialize aiohttp ClientSession
        self.session = aiohttp.ClientSession()

        # 3. Attach global slash command error handler
        self.tree.on_error = handle_app_command_error
        await self.tree.set_translator(CommandTranslator())

        # 4. Load all Cogs dynamically from bot/cogs/
        cogs_dir = Path(__file__).resolve().parent.parent / "cogs"
        loaded_cogs = 0
        for file in cogs_dir.glob("*.py"):
            if file.name.startswith("__") or file.stem.lower() in Config.DISABLED_MODULES or file.stem == "casino":   # casino.py became arcade.py in 1.8.0
                continue
            cog_name = f"bot.cogs.{file.stem}"
            try:
                await self.load_extension(cog_name)
                logger.info("Cog betöltve: %s", cog_name)
                loaded_cogs += 1
            except Exception as e:
                logger.error("Hiba történt a(z) %s cog betöltésekor: %s", cog_name, e, exc_info=True)

        logger.info("Összesen %d cog sikeresen betöltve.", loaded_cogs)

        # 5. Register persistent views
        await self.register_persistent_views()

        # 6. Command Tree diagnosztika (részletes parancslista és forrás ellenőrzés)
        self._log_command_tree_diagnostics()

        # 7. Slash commands: on Discord every server gets its own copy in its own language once we are ready.
        if Config.GUILD_COMMANDS:
            self.db.on_language_change = self.command_languages.changed
            return
        try:
            synced = await self.command_languages.sync_global()
            logger.info("Globális slash commandok szinkronizálva (%d parancs).", synced)
        except Exception as e:
          logger.error("Hiba a slash parancsok szinkronizálása közben: %s", e, exc_info=True)

    def _log_command_tree_diagnostics(self) -> None:
        """Diagnosztikai összefoglaló a regisztrált slash parancsokról és azok eredetéről."""
        commands = self.tree.get_commands()
        logger.info("==================================================")
        logger.info("SLASH COMMAND REGISZTRÁCIÓS DIAGNOSZTIKA")
        logger.info("Összes regisztrált parancs a CommandTree memóriájában: %d db", len(commands))

        from collections import Counter
        name_counts = Counter(c.name for c in commands)
        duplicates = {name: count for name, count in name_counts.items() if count > 1}
        if duplicates:
            logger.error("⚠️ DUPLIKÁLT PARANCSOK A MEMÓRIÁBAN: %s", duplicates)
        else:
            logger.info("✅ Nincs duplikáció a CommandTree memóriájában. Minden parancsnév egyedi.")

        by_origin: dict[str, list[str]] = {}
        for cmd in commands:
            binding = getattr(cmd, "binding", None)
            origin = (
                f"Cog: {binding.__class__.__name__}"
                if binding is not None
                else "Közvetlen tree regisztráció"
            )
            by_origin.setdefault(origin, []).append(cmd.name)

        for origin, cmd_names in sorted(by_origin.items()):
            logger.info("  [%s] (%d db): %s", origin, len(cmd_names), ", ".join(sorted(cmd_names)))
        logger.info("==================================================")

    async def register_persistent_views(self) -> None:
        """Idempotently register global persistent views before the gateway accepts interactions."""
        from bot.views.ticket_views import TicketLaunchView, TicketControlView
        from bot.views.suggestion_views import SuggestionVoteView
        from bot.views.giveaway_views import GiveawayView
        from bot.views.role_views import DynamicRoleButton, RolePanelButton

        views = (
            ("ticket_launch", TicketLaunchView),
            ("ticket_control", TicketControlView),
            ("suggestion_vote", SuggestionVoteView),
            ("giveaway", GiveawayView),
        )
        for key, view_factory in views:
            if key in self._registered_persistent_views:
                continue
            try:
                self.add_view(view_factory())
                self._registered_persistent_views.add(key)
                logger.info("Persistent view regisztrálva: %s", key)
            except Exception:
                # One broken view must not prevent the remaining controls from being restored.
                logger.exception("Persistent view regisztráció sikertelen: %s", key)

        if not self._dynamic_role_items_registered:
            try:
                self.add_dynamic_items(DynamicRoleButton, RolePanelButton)
                self._dynamic_role_items_registered = True
                logger.info("Dynamic role panel gombok regisztrálva.")
            except Exception:
                logger.exception("Dynamic role panel gombok regisztrációja sikertelen.")

        try:
            active = await self.db.count_active_role_panels()
            logger.info("Role panelek: %d aktív panel gombjai újra kattinthatók (persistent).", active)
        except Exception:
            logger.exception("Role panelek számának lekérése sikertelen.")

    async def _run_event(self, coro: Any, event_name: str, *args: Any, **kwargs: Any) -> None:
        """A switched-off feature hears nothing: its listeners are skipped here, in one place for every module."""
        feature = features.COG_FEATURE.get(getattr(getattr(coro, "__self__", None), "qualified_name", "") or "")
        if feature and not self.features.on(feature):
            return
        await super()._run_event(coro, event_name, *args, **kwargs)

    async def on_app_command_completion(self, _interaction: discord.Interaction, command: Any) -> None:
        try:
            await self.db.count_command(command.qualified_name)
        except Exception:  # noqa: BLE001 - statistics must never disturb a command
            logger.debug("Parancs számláló hiba", exc_info=True)

    async def on_ready(self) -> None:
        """Event fired when gateway connection and cache population completes.
        AutoShardedBot többször is tüzelhet - a _synced flag megakadályozza a duplikációt.
        """
        if self._synced:
            return
        self._synced = True
        self._icon_task = asyncio.create_task(app_icons.load(self))

        guild_count = len(self.guilds)
        user_count = sum(guild.member_count or 0 for guild in self.guilds)

        logger.info("==================================================")
        logger.info("BOT SIKERESEN ONLINE ÉS KÉSZEN ÁLL!")
        logger.info("Bejelentkezve mint: %s (ID: %s)", self.user, self.user.id if self.user else "N/A")
        logger.info("Szerverek száma:    %d", guild_count)
        logger.info("Elért felhasználók: %d", user_count)
        logger.info("WebSocket Latency:  %.2f ms", self.latency * 1000)
        logger.info("==================================================")

        # Consistent public activity; developer may override it later via /owner botstatus.
        from bot.services import presence
        await presence.apply(self, force=True)

        if Config.GUILD_COMMANDS:
            synced = await self.command_languages.sync_all()
            logger.info("Slash parancsok frissítve %d szerveren (a többi naprakész volt).", synced)
        else:
            await self.command_languages.clear_all()

    async def on_guild_join(self, guild: discord.Guild) -> None:
        if guild.id in self.features.blocked_servers:
            logger.info("Tiltott szerverre hívták meg a botot, kilép (guild=%s)", guild.id)
            await guild.leave()
            return
        self._joined = asyncio.create_task(self.load_members(guild))
        if not Config.GUILD_COMMANDS:
            return
        try:
            await self.command_languages.sync_guild(guild.id, force=True)
        except discord.HTTPException as exc:
            logger.warning("Slash parancsok regisztrálása sikertelen (guild=%s): %s", guild.id, exc)

    async def close(self) -> None:
        """Gracefully close all background sessions, cogs, and database connections."""
        logger.info("Graceful shutdown folyamat indítása...")

        # 1. Cogok leállítása (leállítja a háttérbeli task loopokat és a zenelejátszókat)
        for cog_name in list(self.cogs.keys()):
            try:
                await self.remove_cog(cog_name)
            except Exception as e:
                logger.warning("Hiba a(z) %s cog leállítása közben: %s", cog_name, e)

        # 2. Discord kapcsolat lezárása
        try:
            await super().close()
        except Exception as e:
            logger.warning("Hiba a Discord kliens lezárásakor: %s", e)

        # 3. aiohttp munkamenet lezárása
        if self.session and not self.session.closed:
            await self.session.close()
            logger.info("aiohttp kliens munkamenet lezárva.")

        # 4. Adatbázis kapcsolat lezárása
        await self.db.close()
        logger.info("Bot leállítása befejeződött.")
