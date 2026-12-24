"""
Database abstraction layer using aiosqlite with clean async interface.
Designed with repository pattern so the backend can easily be swapped
to PostgreSQL (e.g. asyncpg) in the future without changing cogs.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any, Sequence
from urllib.parse import urlparse

import aiosqlite

from bot.core.everywhere import viewer
from bot.core.remote_store import RemoteSync, open_store

logger = logging.getLogger("bot.database")


class Database:
    """Async Database Manager handling schema migrations and queries."""

    def __init__(self, db_path: Path | str, url: str = "", remote_name: str = "vantiq") -> None:
        self.db_path = Path(db_path)
        self.url, self.remote_name = url, remote_name   # MongoDB or Redis; empty = only the SQLite file
        self.remote: RemoteSync | None = None
        self._conn: aiosqlite.Connection | None = None
        self._languages: dict[int, str] = {}
        self.on_language_change: Any = None   # callback(guild_id), set by the bot

    async def connect(self) -> None:
        """Establish connection to the SQLite database."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.db_path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA foreign_keys = ON;")
        await self._conn.execute("PRAGMA journal_mode = WAL;")
        logger.info("Adatbázis kapcsolat sikeresen felépült: %s", self.db_path)
        await self.init_db()
        store = open_store(self.url, self.remote_name) if self.url else None
        if store is not None:
            self.remote = RemoteSync(self._conn, self.db_path, store, files=self.db_path.parent)
            await self.remote.start()
            logger.info("Külső adatbázis csatlakoztatva: %s", urlparse(self.url).scheme)

    async def close(self) -> None:
        """Safely close the database connection."""
        if self.remote:
            await self.remote.stop()
            self.remote = None
        if self._conn:
            await self._conn.close()
            logger.info("Adatbázis kapcsolat lezárva.")

    async def execute(self, query: str, parameters: Sequence[Any] = ()) -> int:
        """Execute an INSERT/UPDATE/DELETE query and return the last row ID."""
        if not self._conn:
            raise RuntimeError("Adatbázis nincs csatlakoztatva!")
        if "guild_settings" in query and "language" in query:
            self._languages.clear()
        async with self._conn.execute(query, parameters) as cursor:
            await self._conn.commit()
            return cursor.lastrowid or 0

    async def executemany(self, query: str, parameters_seq: Sequence[Sequence[Any]]) -> None:
        """Execute a query against all parameter sequences."""
        if not self._conn:
            raise RuntimeError("Adatbázis nincs csatlakoztatva!")
        await self._conn.executemany(query, parameters_seq)
        await self._conn.commit()

    async def fetch_one(self, query: str, parameters: Sequence[Any] = ()) -> dict[str, Any] | None:
        """Fetch a single record as a dictionary."""
        if not self._conn:
            raise RuntimeError("Adatbázis nincs csatlakoztatva!")
        async with self._conn.execute(query, parameters) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else None

    async def fetch_all(self, query: str, parameters: Sequence[Any] = ()) -> list[dict[str, Any]]:
        """Fetch all records matching query as list of dictionaries."""
        if not self._conn:
            raise RuntimeError("Adatbázis nincs csatlakoztatva!")
        async with self._conn.execute(query, parameters) as cursor:
            rows = await cursor.fetchall()
            return [dict(row) for row in rows]

    async def init_db(self) -> None:
        """Create all required tables and indexes if they do not exist."""
        queries = [
            # 1. Guild Settings
            """
            CREATE TABLE IF NOT EXISTS guild_settings (
                guild_id INTEGER PRIMARY KEY,
                disabled_commands TEXT DEFAULT '[]',
                command_channel_ids TEXT DEFAULT '[]',
                log_channel_id INTEGER,
                welcome_channel_id INTEGER,
                welcome_message TEXT DEFAULT 'Welcome {mention} to {server}! You are member #{membercount}!',
                welcome_enabled INTEGER DEFAULT 0,
                welcome_role_id INTEGER,
                welcome_bot_role_id INTEGER,
                goodbye_channel_id INTEGER,
                goodbye_message TEXT DEFAULT '{username} left the server. We now have {membercount} members.',
                goodbye_enabled INTEGER DEFAULT 0,
                ticket_category_id INTEGER,
                ticket_log_channel_id INTEGER,
                ticket_staff_role_id INTEGER,
                mute_role_id INTEGER,
                staff_role_id INTEGER,
                levels_enabled INTEGER DEFAULT 1,
                level_channel_id INTEGER,
                economy_enabled INTEGER DEFAULT 1,
                suggestions_channel_id INTEGER,
                tempvoice_category_id INTEGER,
                tempvoice_channel_id INTEGER,
                antiraid_enabled INTEGER DEFAULT 0,
                antiraid_join_limit INTEGER DEFAULT 5,
                antiraid_action TEXT DEFAULT 'lock'
            );
            """,
            # 2. AutoMod Config
            """
            CREATE TABLE IF NOT EXISTS automod_config (
                guild_id INTEGER PRIMARY KEY,
                enabled INTEGER DEFAULT 0,
                anti_spam INTEGER DEFAULT 1,
                anti_repeated INTEGER DEFAULT 1,
                anti_mentions INTEGER DEFAULT 1,
                mention_limit INTEGER DEFAULT 5,
                anti_emojis INTEGER DEFAULT 0,
                emoji_limit INTEGER DEFAULT 8,
                anti_caps INTEGER DEFAULT 0,
                caps_limit INTEGER DEFAULT 70,
                anti_invites INTEGER DEFAULT 1,
                anti_links INTEGER DEFAULT 0,
                anti_scam INTEGER DEFAULT 1,
                blocked_words TEXT DEFAULT '[]',
                whitelist_roles TEXT DEFAULT '[]',
                whitelist_channels TEXT DEFAULT '[]',
                action TEXT DEFAULT 'delete',
                timeout_duration INTEGER DEFAULT 300
            );
            """,
            # 3. Moderation Cases
            """
            CREATE TABLE IF NOT EXISTS mod_cases (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                case_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                moderator_id INTEGER NOT NULL,
                action TEXT NOT NULL,
                reason TEXT,
                duration INTEGER DEFAULT 0,
                timestamp INTEGER NOT NULL
            );
            """,
            "CREATE INDEX IF NOT EXISTS idx_mod_cases_guild ON mod_cases(guild_id, case_id);",
            "CREATE INDEX IF NOT EXISTS idx_mod_cases_user ON mod_cases(guild_id, user_id);",
            # 4. Warnings
            """
            CREATE TABLE IF NOT EXISTS warnings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                case_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                moderator_id INTEGER NOT NULL,
                reason TEXT NOT NULL,
                timestamp INTEGER NOT NULL
            );
            """,
            "CREATE INDEX IF NOT EXISTS idx_warnings_user ON warnings(guild_id, user_id);",
            # 5. Tickets
            """
            CREATE TABLE IF NOT EXISTS tickets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                ticket_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                ticket_type TEXT NOT NULL,
                status TEXT DEFAULT 'open',
                claimed_by INTEGER,
                created_at INTEGER NOT NULL,
                closed_at INTEGER,
                close_reason TEXT
            );
            """,
            "CREATE INDEX IF NOT EXISTS idx_tickets_channel ON tickets(channel_id);",
            "CREATE INDEX IF NOT EXISTS idx_tickets_user ON tickets(guild_id, user_id, status);",
            # Ticket panel templates (multiple panels and categories per guild).
            """
            CREATE TABLE IF NOT EXISTS ticket_panels (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                channel_id INTEGER,
                message_id INTEGER,
                published_channel_id INTEGER,
                title TEXT NOT NULL,
                description TEXT NOT NULL,
                footer TEXT NOT NULL DEFAULT '',
                color TEXT NOT NULL DEFAULT '#5865f2',
                title_hu TEXT NOT NULL DEFAULT '',
                description_hu TEXT NOT NULL DEFAULT '',
                footer_hu TEXT NOT NULL DEFAULT '',
                categories TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            );
            """,
            "CREATE INDEX IF NOT EXISTS idx_ticket_panels_guild ON ticket_panels(guild_id);",
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_ticket_panels_msg ON ticket_panels(message_id) WHERE message_id IS NOT NULL;",
            # 6. Levels (XP)
            """
            CREATE TABLE IF NOT EXISTS levels (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                xp INTEGER DEFAULT 0,
                level INTEGER DEFAULT 0,
                last_message_ts REAL DEFAULT 0,
                PRIMARY KEY (guild_id, user_id)
            );
            """,
            "CREATE INDEX IF NOT EXISTS idx_levels_xp ON levels(guild_id, xp DESC);",
            # 7. Level Rewards
            """
            CREATE TABLE IF NOT EXISTS level_rewards (
                guild_id INTEGER NOT NULL,
                level INTEGER NOT NULL,
                role_id INTEGER NOT NULL,
                PRIMARY KEY (guild_id, level)
            );
            """,
            # 8. Economy
            """
            CREATE TABLE IF NOT EXISTS economy (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                wallet INTEGER DEFAULT 0,
                bank INTEGER DEFAULT 0,
                last_daily REAL DEFAULT 0,
                last_work REAL DEFAULT 0,
                PRIMARY KEY (guild_id, user_id)
            );
            """,
            "CREATE INDEX IF NOT EXISTS idx_economy_balance ON economy(guild_id, wallet + bank DESC);",
            # 9. Shop Items
            """
            CREATE TABLE IF NOT EXISTS shop_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                price INTEGER NOT NULL,
                role_id INTEGER,
                description TEXT
            );
            """,
            # 10. User Inventories
            """
            CREATE TABLE IF NOT EXISTS inventories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                item_id INTEGER NOT NULL,
                quantity INTEGER DEFAULT 1,
                bought_at INTEGER NOT NULL,
                FOREIGN KEY (item_id) REFERENCES shop_items(id) ON DELETE CASCADE
            );
            """,
            # 11. Reaction / Button Roles
            """
            CREATE TABLE IF NOT EXISTS reaction_roles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                role_id INTEGER NOT NULL,
                emoji TEXT,
                label TEXT NOT NULL,
                style TEXT DEFAULT 'button'
            );
            """,
            "CREATE INDEX IF NOT EXISTS idx_reaction_roles_msg ON reaction_roles(message_id);",
            # 12. Suggestions
            """
            CREATE TABLE IF NOT EXISTS suggestions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                suggestion_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                content TEXT NOT NULL,
                status TEXT DEFAULT 'Pending',
                upvotes TEXT DEFAULT '[]',
                downvotes TEXT DEFAULT '[]',
                reason TEXT,
                timestamp INTEGER NOT NULL
            );
            """,
            "CREATE INDEX IF NOT EXISTS idx_suggestions_msg ON suggestions(message_id);",
            # 13. Reminders
            """
            CREATE TABLE IF NOT EXISTS reminders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                guild_id INTEGER,
                channel_id INTEGER NOT NULL,
                message TEXT NOT NULL,
                remind_at INTEGER NOT NULL,
                created_at INTEGER NOT NULL,
                completed INTEGER DEFAULT 0
            );
            """,
            "CREATE INDEX IF NOT EXISTS idx_reminders_active ON reminders(completed, remind_at);",
            # 14. Giveaways
            """
            CREATE TABLE IF NOT EXISTS giveaways (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                prize TEXT NOT NULL,
                winner_count INTEGER DEFAULT 1,
                end_time INTEGER NOT NULL,
                host_id INTEGER NOT NULL,
                ended INTEGER DEFAULT 0,
                participants TEXT DEFAULT '[]',
                options TEXT DEFAULT '{}'
            );
            """,
            "CREATE INDEX IF NOT EXISTS idx_giveaways_active ON giveaways(ended, end_time);",
            # Role based mutes (/mute) with optional expiry
            """
            CREATE TABLE IF NOT EXISTS marriages (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                partner_id INTEGER NOT NULL,
                since INTEGER NOT NULL,
                PRIMARY KEY (guild_id, user_id)
            );
            """,
            """
            CREATE TABLE IF NOT EXISTS lastfm_accounts (
                user_id INTEGER PRIMARY KEY,
                name TEXT NOT NULL
            );
            """,
            """
            CREATE TABLE IF NOT EXISTS nameday_users (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                PRIMARY KEY (guild_id, user_id)
            );
            """,
            """
            CREATE TABLE IF NOT EXISTS invite_joins (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                inviter_id INTEGER,
                code TEXT,
                at INTEGER NOT NULL,
                left_at INTEGER,
                fake INTEGER DEFAULT 0,
                PRIMARY KEY (guild_id, user_id)
            );
            """,
            "CREATE INDEX IF NOT EXISTS idx_invite_joins ON invite_joins(guild_id, inviter_id);",
            """
            CREATE TABLE IF NOT EXISTS questions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                user_id INTEGER,
                text TEXT NOT NULL,
                answer TEXT,
                status TEXT DEFAULT 'waiting',
                created INTEGER NOT NULL
            );
            """,
            "CREATE INDEX IF NOT EXISTS idx_questions ON questions(guild_id, status);",
            """
            CREATE TABLE IF NOT EXISTS question_answers (
                guild_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                text TEXT,
                tries INTEGER DEFAULT 1,
                correct INTEGER DEFAULT 0,
                at INTEGER NOT NULL,
                PRIMARY KEY (guild_id, message_id, user_id)
            );
            """,
            """
            CREATE TABLE IF NOT EXISTS temp_roles (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                role_id INTEGER NOT NULL,
                until INTEGER NOT NULL,
                given_by INTEGER,
                PRIMARY KEY (guild_id, user_id, role_id)
            );
            """,
            """
            CREATE TABLE IF NOT EXISTS verified (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                at INTEGER NOT NULL,
                PRIMARY KEY (guild_id, user_id)
            );
            """,
            """
            CREATE TABLE IF NOT EXISTS mutes (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                until INTEGER,
                PRIMARY KEY (guild_id, user_id)
            );
            """,
            # Epic Games free games notifier
            """
            CREATE TABLE IF NOT EXISTS epic_settings (
                guild_id INTEGER PRIMARY KEY,
                channel_id INTEGER NOT NULL,
                role_id INTEGER,
                include_upcoming INTEGER DEFAULT 1
            );
            """,
            """
            CREATE TABLE IF NOT EXISTS epic_posted (
                guild_id INTEGER NOT NULL,
                offer_key TEXT NOT NULL,
                posted_at INTEGER NOT NULL,
                PRIMARY KEY (guild_id, offer_key)
            );
            """,
            # 15. Temp Voice Channels
            """
            CREATE TABLE IF NOT EXISTS temp_voice (
                channel_id INTEGER PRIMARY KEY,
                guild_id INTEGER NOT NULL,
                owner_id INTEGER NOT NULL,
                created_at INTEGER NOT NULL
            );
            """,
            # 16. DISBOARD Bump Settings
            """
            CREATE TABLE IF NOT EXISTS bump_settings (
                guild_id INTEGER PRIMARY KEY,
                enabled INTEGER DEFAULT 0,
                channel_id INTEGER,
                ping_role_id INTEGER,
                grace_minutes INTEGER DEFAULT 15
            );
            """,
            # 17. DISBOARD Bump Stats
            """
            CREATE TABLE IF NOT EXISTS bump_stats (
                guild_id INTEGER PRIMARY KEY,
                current_streak INTEGER DEFAULT 0,
                best_streak INTEGER DEFAULT 0,
                total_bumps INTEGER DEFAULT 0,
                last_bump_at INTEGER,
                next_bump_at INTEGER,
                reminder_sent INTEGER DEFAULT 0,
                last_bumper_id INTEGER
            );
            """,
            "CREATE INDEX IF NOT EXISTS idx_bump_stats_remind ON bump_stats(reminder_sent, next_bump_at);",
            # 18. DISBOARD Bump History
            """
            CREATE TABLE IF NOT EXISTS bump_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                user_id INTEGER,
                bumped_at INTEGER NOT NULL
            );
            """,
            "CREATE INDEX IF NOT EXISTS idx_bump_history_guild ON bump_history(guild_id, bumped_at DESC);",
            # 19. DISBOARD Processed Messages (Deduplication)
            """
            CREATE TABLE IF NOT EXISTS bump_processed_messages (
                message_id INTEGER PRIMARY KEY,
                processed_at INTEGER NOT NULL
            );
            """,
            # 20. Music Settings
            """
            CREATE TABLE IF NOT EXISTS music_settings (
                guild_id INTEGER PRIMARY KEY,
                default_volume INTEGER DEFAULT 75,
                dj_role_id INTEGER,
                dj_only INTEGER DEFAULT 0,
                autoplay INTEGER DEFAULT 0,
                stay_247 INTEGER DEFAULT 0,
                announce_channel_id INTEGER
            );
            """,
            # 21. User Statistics
            """
            CREATE TABLE IF NOT EXISTS user_stats (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                message_count INTEGER DEFAULT 0,
                voice_seconds INTEGER DEFAULT 0,
                tracks_requested INTEGER DEFAULT 0,
                skips_used INTEGER DEFAULT 0,
                music_listened_seconds INTEGER DEFAULT 0,
                first_seen INTEGER NOT NULL,
                last_seen INTEGER NOT NULL,
                PRIMARY KEY (guild_id, user_id)
            );
            """,
            "CREATE INDEX IF NOT EXISTS idx_user_stats_msgs ON user_stats(guild_id, message_count DESC);",
            "CREATE INDEX IF NOT EXISTS idx_user_stats_voice ON user_stats(guild_id, voice_seconds DESC);",
            "CREATE INDEX IF NOT EXISTS idx_user_stats_music ON user_stats(guild_id, music_listened_seconds DESC);",
            # 22. Guild Statistics
            """
            CREATE TABLE IF NOT EXISTS guild_stats (
                guild_id INTEGER PRIMARY KEY,
                total_messages INTEGER DEFAULT 0,
                total_voice_seconds INTEGER DEFAULT 0,
                total_tracks_played INTEGER DEFAULT 0,
                total_music_seconds INTEGER DEFAULT 0,
                first_tracked INTEGER NOT NULL,
                last_tracked INTEGER NOT NULL
            );
            """,
            # 23. Channel Statistics
            """
            CREATE TABLE IF NOT EXISTS channel_stats (
                guild_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                message_count INTEGER DEFAULT 0,
                voice_seconds INTEGER DEFAULT 0,
                last_active INTEGER NOT NULL,
                PRIMARY KEY (guild_id, channel_id)
            );
            """,
            "CREATE INDEX IF NOT EXISTS idx_channel_stats_msgs ON channel_stats(guild_id, message_count DESC);",
            "CREATE INDEX IF NOT EXISTS idx_channel_stats_voice ON channel_stats(guild_id, voice_seconds DESC);",
            # 24. Daily User Statistics
            """
            CREATE TABLE IF NOT EXISTS daily_user_stats (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                date TEXT NOT NULL,
                message_count INTEGER DEFAULT 0,
                voice_seconds INTEGER DEFAULT 0,
                tracks_requested INTEGER DEFAULT 0,
                skips_used INTEGER DEFAULT 0,
                music_listened_seconds INTEGER DEFAULT 0,
                PRIMARY KEY (guild_id, user_id, date)
            );
            """,
            "CREATE INDEX IF NOT EXISTS idx_daily_user_stats_date ON daily_user_stats(guild_id, date);",
            "CREATE INDEX IF NOT EXISTS idx_daily_user_stats_user ON daily_user_stats(guild_id, user_id, date);",
            # 25. Daily Guild Statistics
            """
            CREATE TABLE IF NOT EXISTS daily_guild_stats (
                guild_id INTEGER NOT NULL,
                date TEXT NOT NULL,
                message_count INTEGER DEFAULT 0,
                voice_seconds INTEGER DEFAULT 0,
                tracks_played INTEGER DEFAULT 0,
                music_seconds INTEGER DEFAULT 0,
                PRIMARY KEY (guild_id, date)
            );
            """,
            "CREATE INDEX IF NOT EXISTS idx_daily_guild_stats_date ON daily_guild_stats(guild_id, date);",
            # 26. Music Track Statistics
            """
            CREATE TABLE IF NOT EXISTS music_stats (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                requester_id INTEGER,
                title TEXT NOT NULL,
                artist TEXT NOT NULL,
                source TEXT NOT NULL,
                duration_seconds INTEGER DEFAULT 0,
                actually_played_seconds INTEGER DEFAULT 0,
                status TEXT NOT NULL,
                requested_at INTEGER NOT NULL
            );
            """,
            "CREATE INDEX IF NOT EXISTS idx_music_stats_guild ON music_stats(guild_id, requested_at DESC);",
            "CREATE INDEX IF NOT EXISTS idx_music_stats_req ON music_stats(guild_id, requester_id);",
            "CREATE INDEX IF NOT EXISTS idx_music_stats_track ON music_stats(guild_id, title, artist);",
            # 27. Voice Sessions
            """
            CREATE TABLE IF NOT EXISTS voice_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                joined_at INTEGER NOT NULL,
                left_at INTEGER,
                duration_seconds INTEGER DEFAULT 0,
                is_active INTEGER DEFAULT 1
            );
            """,
            "CREATE INDEX IF NOT EXISTS idx_voice_sessions_act ON voice_sessions(guild_id, user_id, is_active);",
            "CREATE INDEX IF NOT EXISTS idx_voice_sessions_chan ON voice_sessions(guild_id, channel_id);",
            # 29. Statistics of the small games (/arcade)
            """
            CREATE TABLE IF NOT EXISTS arcade_stats (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                games INTEGER DEFAULT 0,
                wins INTEGER DEFAULT 0,
                wagered INTEGER DEFAULT 0,
                profit INTEGER DEFAULT 0,
                biggest_win INTEGER DEFAULT 0,
                PRIMARY KEY (guild_id, user_id)
            );
            """,
            # 30. Hunt zoo (owo-style collection)
            """
            CREATE TABLE IF NOT EXISTS zoo (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                animal TEXT NOT NULL,
                count INTEGER DEFAULT 0,
                PRIMARY KEY (guild_id, user_id, animal)
            );
            """,
            # 29. Server structure backups (JSON snapshot, see bot/services/backups.py)
            """
            CREATE TABLE IF NOT EXISTS guild_backups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                created_by INTEGER NOT NULL,
                created_at INTEGER NOT NULL,
                data TEXT NOT NULL
            );
            """,
            # 30. Button role panels (/rolepanel). custom_id = vantiq:rolepanel:<panel_id>:<button_id>
            """
            CREATE TABLE IF NOT EXISTS role_panels (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                message_id INTEGER,
                name TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL DEFAULT '',
                description TEXT NOT NULL DEFAULT '',
                color INTEGER NOT NULL DEFAULT 5793266,
                thumbnail_url TEXT,
                image_url TEXT,
                footer TEXT,
                exclusive INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'draft',
                created_by INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            );
            """,
            "CREATE INDEX IF NOT EXISTS idx_role_panels_guild ON role_panels(guild_id);",
            "CREATE INDEX IF NOT EXISTS idx_role_panels_message ON role_panels(message_id);",
            """
            CREATE TABLE IF NOT EXISTS role_panel_buttons (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                panel_id INTEGER NOT NULL REFERENCES role_panels(id) ON DELETE CASCADE,
                role_id INTEGER NOT NULL,
                label TEXT NOT NULL DEFAULT '',
                emoji TEXT,
                style TEXT NOT NULL DEFAULT 'secondary',
                position INTEGER NOT NULL DEFAULT 0,
                custom_id TEXT UNIQUE,
                UNIQUE(panel_id, role_id)
            );
            """,
            "CREATE INDEX IF NOT EXISTS idx_role_panel_buttons_panel ON role_panel_buttons(panel_id);",
            # Stream alerts (Twitch / YouTube / TikTok)
            """
            CREATE TABLE IF NOT EXISTS stream_alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                platform TEXT NOT NULL,
                account TEXT NOT NULL,
                display_name TEXT NOT NULL,
                channel_id INTEGER NOT NULL,
                role_id INTEGER,
                live_message TEXT,
                video_message TEXT,
                notify_live INTEGER DEFAULT 1,
                notify_videos INTEGER DEFAULT 1,
                enabled INTEGER DEFAULT 1,
                live_id TEXT,
                live_message_id INTEGER,
                live_channel_id INTEGER,
                seen_videos TEXT DEFAULT '[]',
                baseline_done INTEGER DEFAULT 0,
                last_checked INTEGER,
                last_error TEXT,
                last_post_at INTEGER,
                created_by INTEGER,
                created_at INTEGER NOT NULL,
                UNIQUE (guild_id, platform, account)
            );
            """,
            "CREATE INDEX IF NOT EXISTS idx_stream_alerts_platform ON stream_alerts(platform, account);",
            # Per-server API keys for stream alerts (the bot is public: every server brings its own)
            """
            CREATE TABLE IF NOT EXISTS stream_credentials (
                guild_id INTEGER PRIMARY KEY,
                twitch_client_id TEXT,
                twitch_client_secret TEXT,
                youtube_api_key TEXT,
                tiktok_rss_url TEXT,
                updated_by INTEGER,
                updated_at INTEGER
            );
            """,
            # Starboard
            """
            CREATE TABLE IF NOT EXISTS starboard_settings (
                guild_id INTEGER PRIMARY KEY,
                enabled INTEGER DEFAULT 0,
                channel_id INTEGER,
                emoji TEXT DEFAULT '⭐',
                threshold INTEGER DEFAULT 3,
                allow_self INTEGER DEFAULT 0,
                ignored_channels TEXT DEFAULT '[]'
            );
            """,
            """
            CREATE TABLE IF NOT EXISTS starboard_posts (
                guild_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                author_id INTEGER,
                star_message_id INTEGER,
                stars INTEGER DEFAULT 0,
                PRIMARY KEY (guild_id, message_id)
            );
            """,
            # Statistics channels (voice channels whose name shows a live counter)
            """
            CREATE TABLE IF NOT EXISTS stat_channels (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL UNIQUE,
                template TEXT NOT NULL,
                last_name TEXT,
                last_update INTEGER DEFAULT 0,
                last_error TEXT,
                created_at INTEGER NOT NULL
            );
            """,
            "CREATE INDEX IF NOT EXISTS idx_stat_channels_guild ON stat_channels(guild_id);",
            # Channel games: counting and Hungarian word chain
            """
            CREATE TABLE IF NOT EXISTS counting_settings (
                guild_id INTEGER PRIMARY KEY,
                enabled INTEGER DEFAULT 0,
                channel_id INTEGER,
                current INTEGER DEFAULT 0,
                high_score INTEGER DEFAULT 0,
                last_user_id INTEGER,
                last_message_id INTEGER,
                no_double INTEGER DEFAULT 1,
                reset_on_fail INTEGER DEFAULT 1,
                numbers_only INTEGER DEFAULT 1,
                total INTEGER DEFAULT 0,
                fails INTEGER DEFAULT 0
            );
            """,
            """
            CREATE TABLE IF NOT EXISTS wordchain_settings (
                guild_id INTEGER PRIMARY KEY,
                enabled INTEGER DEFAULT 0,
                channel_id INTEGER,
                last_word TEXT,
                last_user_id INTEGER,
                last_message_id INTEGER,
                chain_length INTEGER DEFAULT 0,
                record INTEGER DEFAULT 0,
                no_double INTEGER DEFAULT 1,
                no_repeat INTEGER DEFAULT 1,
                reset_on_fail INTEGER DEFAULT 0,
                merge_accents INTEGER DEFAULT 1,
                allow_names INTEGER DEFAULT 1,
                custom_words TEXT DEFAULT '[]'
            );
            """,
            """
            CREATE TABLE IF NOT EXISTS wordchain_used (
                guild_id INTEGER NOT NULL,
                word TEXT NOT NULL,
                PRIMARY KEY (guild_id, word)
            );
            """,
            # Honeypot ("trap") channel: whoever writes there is kicked / softbanned automatically
            """
            CREATE TABLE IF NOT EXISTS honeypot_settings (
                guild_id INTEGER PRIMARY KEY,
                enabled INTEGER DEFAULT 0,
                channel_id INTEGER,
                action TEXT DEFAULT 'softban',
                delete_hours INTEGER DEFAULT 1,
                ignored_roles TEXT DEFAULT '[]',
                notify_user INTEGER DEFAULT 1,
                post_warning INTEGER DEFAULT 1,
                warning_channel_id INTEGER,
                warning_message_id INTEGER,
                caught INTEGER DEFAULT 0
            );
            """,
            # Server log routing (per-category channels, per-event switches) - see bot/cogs/logging.py
            """
            CREATE TABLE IF NOT EXISTS log_settings (
                guild_id INTEGER PRIMARY KEY,
                data TEXT DEFAULT '{}'
            );
            """,
            # Birthdays (day + month only, never the year)
            """
            CREATE TABLE IF NOT EXISTS birthdays (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                month INTEGER NOT NULL,
                day INTEGER NOT NULL,
                PRIMARY KEY (guild_id, user_id)
            );
            """,
            "CREATE INDEX IF NOT EXISTS idx_birthdays_date ON birthdays(guild_id, month, day);",
            """
            CREATE TABLE IF NOT EXISTS birthday_settings (
                guild_id INTEGER PRIMARY KEY,
                enabled INTEGER DEFAULT 0,
                channel_id INTEGER,
                role_id INTEGER,
                message TEXT,
                last_run TEXT
            );
            """,
            # Optional per-server switches of newer modules (tickets+, games, holidays) - see bot/services/extras.py
            "CREATE TABLE IF NOT EXISTS command_stamps (guild_id INTEGER PRIMARY KEY, stamp TEXT NOT NULL);",
            "CREATE TABLE IF NOT EXISTS guild_extras (guild_id INTEGER PRIMARY KEY, data TEXT NOT NULL DEFAULT '{}');",
            # /game results
            """
            CREATE TABLE IF NOT EXISTS game_stats (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                game TEXT NOT NULL,
                wins INTEGER NOT NULL DEFAULT 0,
                losses INTEGER NOT NULL DEFAULT 0,
                draws INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (guild_id, user_id, game)
            );
            """,
            # Everything of the economy besides the balance (streak, bank level, quests, businesses): see bot/services/economy.py
            """
            CREATE TABLE IF NOT EXISTS eco_state (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                data TEXT NOT NULL DEFAULT '{}',
                PRIMARY KEY (guild_id, user_id)
            );
            """,
            # A server's own slash commands
            """
            CREATE TABLE IF NOT EXISTS custom_commands (
                guild_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                data TEXT NOT NULL,
                uses INTEGER NOT NULL DEFAULT 0,
                updated_at INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (guild_id, name)
            );
            """,
            # Bans that end by themselves
            """
            CREATE TABLE IF NOT EXISTS temp_bans (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                until INTEGER NOT NULL,
                PRIMARY KEY (guild_id, user_id)
            );
            """,
            # A message or channel name that shows the state of a Minecraft server
            """
            CREATE TABLE IF NOT EXISTS mc_status (
                guild_id INTEGER PRIMARY KEY,
                address TEXT NOT NULL,
                bedrock INTEGER NOT NULL DEFAULT 0,
                channel_id INTEGER NOT NULL DEFAULT 0,
                message_id INTEGER NOT NULL DEFAULT 0,
                online INTEGER NOT NULL DEFAULT -1,
                fails INTEGER NOT NULL DEFAULT 0
            );
            """,
            # News channels: topics, newspapers and filters are in "data", posted articles in "seen"
            """
            CREATE TABLE IF NOT EXISTS news_feeds (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                role_id INTEGER,
                enabled INTEGER NOT NULL DEFAULT 1,
                data TEXT NOT NULL DEFAULT '{}',
                seen TEXT NOT NULL DEFAULT '[]',
                fails INTEGER NOT NULL DEFAULT 0,
                last_run INTEGER NOT NULL DEFAULT 0,
                error TEXT
            );
            """,
            "CREATE INDEX IF NOT EXISTS idx_news_feeds_guild ON news_feeds (guild_id);",
            # Permissions that only count inside the bot
            """
            CREATE TABLE IF NOT EXISTS fake_permissions (
                guild_id INTEGER NOT NULL,
                role_id INTEGER NOT NULL,
                permissions INTEGER NOT NULL,
                PRIMARY KEY (guild_id, role_id)
            );
            """,
            # Small settings of the bot itself: feature states, blocklist, activity text
            "CREATE TABLE IF NOT EXISTS bot_state (name TEXT PRIMARY KEY, data TEXT NOT NULL);",
            """
            CREATE TABLE IF NOT EXISTS command_usage (
                day TEXT NOT NULL,
                command TEXT NOT NULL,
                uses INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (day, command)
            );
            """,
        ]

        if not self._conn:
            raise RuntimeError("Database connection unavailable for init.")

        for statement in queries:
            await self._conn.execute(statement)

        # Additive column migrations for databases created by older versions
        migrations = {
            "guild_settings": {"disabled_commands": "TEXT DEFAULT '[]'", "command_channel_ids": "TEXT DEFAULT '[]'", "language": "TEXT DEFAULT 'en'", "bot_bio": "TEXT", "bot_avatar_url": "TEXT",
                               "bot_banner_url": "TEXT", "onboarding_completed": "INTEGER DEFAULT 0"},
            "reminders": {"language": "TEXT"},
            "tickets": {"priority": "TEXT", "rating": "INTEGER", "feedback": "TEXT", "answers": "TEXT",
                        "warned_at": "INTEGER"},
            "wordchain_settings": {"allow_names": "INTEGER DEFAULT 1"},
            "daily_user_stats": {"xp": "INTEGER DEFAULT 0", "wins": "INTEGER DEFAULT 0"},
            "giveaways": {"options": "TEXT DEFAULT '{}'"},
            "shop_items": {"stock": "INTEGER NOT NULL DEFAULT -1", "max_each": "INTEGER NOT NULL DEFAULT 0", "active": "INTEGER NOT NULL DEFAULT 1"},
            "arcade_stats": {"wagered": "INTEGER DEFAULT 0", "profit": "INTEGER DEFAULT 0", "biggest_win": "INTEGER DEFAULT 0"},   # an early 1.8.0 came without them
        }
        for table, cols in migrations.items():
            async with self._conn.execute(f"PRAGMA table_info({table})") as cur:
                existing = {row[1] for row in await cur.fetchall()}
            for col, ddl in cols.items():
                if col not in existing:
                    await self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")

        # 1.1.0: commands got new names, and text prefixes are gone for good.
        async with self._conn.execute("SELECT 1 FROM bot_state WHERE name = 'commands_1_1'") as cur:
            renamed = await cur.fetchone()
        if not renamed:
            import json
            from bot.core.command_catalog import RENAMED
            async with self._conn.execute("SELECT guild_id, disabled_commands FROM guild_settings WHERE disabled_commands != '[]'") as cur:
                rows = await cur.fetchall()
            for row in rows:
                try:
                    names = sorted({RENAMED.get(str(n), str(n)) for n in json.loads(row[1] or "[]")})
                except (TypeError, ValueError):
                    continue
                await self._conn.execute("UPDATE guild_settings SET disabled_commands = ? WHERE guild_id = ?", (json.dumps(names), row[0]))
            async with self._conn.execute("PRAGMA table_info(guild_settings)") as cur:
                old_prefix = any(r[1] == "prefix" for r in await cur.fetchall())
            if old_prefix:
                try:
                    await self._conn.execute("ALTER TABLE guild_settings DROP COLUMN prefix")
                except Exception:  # noqa: BLE001 - SQLite before 3.35 can't; nothing reads the column
                    logger.debug("A régi prefix oszlop megmaradt")
            await self._conn.execute("INSERT INTO bot_state (name, data) VALUES ('commands_1_1', '1')")

        # 1.4.0: commands moved into groups; switched-off commands keep their state under the new name.
        # 1.10.0: /eco games is /arcade.
        # 1.7.0: /social, /gamenews and the new /news became /alerts.
        import json
        for mark in ("commands_1_4", "commands_1_7", "commands_1_8", "commands_1_10"):
            async with self._conn.execute("SELECT 1 FROM bot_state WHERE name = ?", (mark,)) as cur:
                if await cur.fetchone():
                    continue
            from bot.core.command_layout import renamed as new_name
            async with self._conn.execute("SELECT guild_id, disabled_commands FROM guild_settings WHERE disabled_commands != '[]'") as cur:
                rows = await cur.fetchall()
            for row in rows:
                try:
                    names = sorted({new_name(str(n)) for n in json.loads(row[1] or "[]")} - ({"setup", "minecraft"} if mark == "commands_1_4" else set()))
                    if mark == "commands_1_10" and "eco" in names:   # the coin games were a part of /eco
                        names = sorted({*names, "arcade"})
                except (TypeError, ValueError):
                    continue
                await self._conn.execute("UPDATE guild_settings SET disabled_commands = ? WHERE guild_id = ?", (json.dumps(names), row[0]))
            async with self._conn.execute("SELECT DISTINCT command FROM command_usage") as cur:
                used = [r[0] for r in await cur.fetchall()]
            for name in used:
                if new_name(name) != name:
                    await self._conn.execute("INSERT INTO command_usage (day, command, uses) SELECT day, ?, uses FROM command_usage WHERE command = ? "
                                             "ON CONFLICT(day, command) DO UPDATE SET uses = uses + excluded.uses", (new_name(name), name))
                    await self._conn.execute("DELETE FROM command_usage WHERE command = ?", (name,))
            await self._conn.execute("INSERT INTO bot_state (name, data) VALUES (?, '1')", (mark,))

        # 1.8.0: the statistics of the games have a new table.
        async with self._conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'casino_stats'") as cur:
            old = await cur.fetchone()
        if old:
            await self._conn.execute("INSERT OR IGNORE INTO arcade_stats (guild_id, user_id, games, wins, wagered, profit, biggest_win) "
                                     "SELECT guild_id, user_id, games, wins, wagered, profit, biggest_win FROM casino_stats")
            await self._conn.execute("DROP TABLE casino_stats")

        # "games off" lives on as the /game switch of the Commands page.
        import json
        async with self._conn.execute("SELECT guild_id, data FROM guild_extras WHERE data LIKE '%\"games_enabled\"%' OR data LIKE '%\"games_channels\"%'") as cur:
            rows = await cur.fetchall()
        for row in rows:
            try:
                data = json.loads(row[1])
                off = data.pop("games_enabled", 1) in (0, False)
                data.pop("games_channels", None)
            except (TypeError, ValueError, AttributeError):
                continue
            if off:
                await self._conn.execute("INSERT OR IGNORE INTO guild_settings (guild_id) VALUES (?)", (row[0],))
                async with self._conn.execute("SELECT disabled_commands FROM guild_settings WHERE guild_id = ?", (row[0],)) as cur:
                    known = await cur.fetchone()
                try:
                    disabled = [str(x) for x in json.loads(known[0] or "[]")] if known else []
                except ValueError:
                    disabled = []
                await self._conn.execute("UPDATE guild_settings SET disabled_commands = ? WHERE guild_id = ?", (json.dumps(sorted({*disabled, "game"})), row[0]))
            await self._conn.execute("UPDATE guild_extras SET data = ? WHERE guild_id = ?", (json.dumps(data, ensure_ascii=False), row[0]))

        await self._conn.commit()
        logger.info("Adatbázis táblák és indexek sikeresen inicializálva.")

    # =========================================================================
    # GUILD SETTINGS REPOSITORY
    # =========================================================================

    async def column_default(self, table: str, column: str) -> Any:
        """What a column of a settings table holds for a new server. Used by /settings reset."""
        for row in await self.fetch_all(f"PRAGMA table_info({table})"):
            if row["name"] == column:
                return None if row["dflt_value"] is None else next(iter((await self.fetch_one(f"SELECT {row['dflt_value']} AS x") or {}).values()), None)
        raise KeyError(column)

    async def get_guild_settings(self, guild_id: int) -> dict[str, Any]:
        """Fetch settings for a guild, creating default record if missing."""
        row = await self.fetch_one(
            "SELECT * FROM guild_settings WHERE guild_id = ?", (guild_id,)
        )
        if not row:
            await self.execute(
                "INSERT OR IGNORE INTO guild_settings (guild_id) VALUES (?)",
                (guild_id,),
            )
            row = await self.fetch_one(
                "SELECT * FROM guild_settings WHERE guild_id = ?", (guild_id,)
            )
        return row or {"guild_id": guild_id}

    async def update_guild_settings(self, guild_id: int, **kwargs: Any) -> None:
        """Update arbitrary settings columns for a specific guild."""
        if not kwargs:
            return
        await self.get_guild_settings(guild_id)  # ensure exists
        columns = ", ".join(f"{key} = ?" for key in kwargs.keys())
        values = list(kwargs.values()) + [guild_id]
        await self.execute(
            f"UPDATE guild_settings SET {columns} WHERE guild_id = ?", values
        )
        if "language" in kwargs:
            self._languages.pop(guild_id, None)
            if self.on_language_change is not None:
                self.on_language_change(guild_id)

    async def get_command_stamp(self, guild_id: int) -> str | None:
        row = await self.fetch_one("SELECT stamp FROM command_stamps WHERE guild_id = ?", (guild_id,))
        return row["stamp"] if row else None

    async def set_command_stamp(self, guild_id: int, stamp: str) -> None:
        await self.execute("INSERT INTO command_stamps (guild_id, stamp) VALUES (?, ?) "
                           "ON CONFLICT(guild_id) DO UPDATE SET stamp = excluded.stamp", (guild_id, stamp))

    # =========================================================================
    # MUTES
    # =========================================================================

    async def set_mute(self, guild_id: int, user_id: int, until: int | None) -> None:
        await self.execute(
            "INSERT INTO mutes (guild_id, user_id, until) VALUES (?, ?, ?) "
            "ON CONFLICT(guild_id, user_id) DO UPDATE SET until = excluded.until",
            (guild_id, user_id, until),
        )

    async def get_mute(self, guild_id: int, user_id: int) -> dict[str, Any] | None:
        return await self.fetch_one("SELECT * FROM mutes WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))

    async def remove_mute(self, guild_id: int, user_id: int) -> None:
        await self.execute("DELETE FROM mutes WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))

    async def get_expired_mutes(self, now: int) -> list[dict[str, Any]]:
        return await self.fetch_all("SELECT * FROM mutes WHERE until IS NOT NULL AND until <= ?", (now,))

    # =========================================================================
    # EPIC GAMES NOTIFIER
    # =========================================================================

    async def get_epic_settings(self, guild_id: int) -> dict[str, Any] | None:
        return await self.fetch_one("SELECT * FROM epic_settings WHERE guild_id = ?", (guild_id,))

    async def list_epic_settings(self) -> list[dict[str, Any]]:
        return await self.fetch_all("SELECT * FROM epic_settings")

    async def set_epic_settings(self, guild_id: int, channel_id: int, role_id: int | None, include_upcoming: bool) -> None:
        await self.execute(
            "INSERT INTO epic_settings (guild_id, channel_id, role_id, include_upcoming) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(guild_id) DO UPDATE SET channel_id = excluded.channel_id, role_id = excluded.role_id, "
            "include_upcoming = excluded.include_upcoming",
            (guild_id, channel_id, role_id, int(include_upcoming)),
        )

    async def delete_epic_settings(self, guild_id: int) -> bool:
        existed = await self.get_epic_settings(guild_id) is not None
        await self.execute("DELETE FROM epic_settings WHERE guild_id = ?", (guild_id,))
        return existed

    async def epic_posted_keys(self, guild_id: int) -> set[str]:
        rows = await self.fetch_all("SELECT offer_key FROM epic_posted WHERE guild_id = ?", (guild_id,))
        return {row["offer_key"] for row in rows}

    async def mark_epic_posted(self, guild_id: int, keys: list[str], now: int) -> None:
        if keys:
            await self.executemany(
                "INSERT OR IGNORE INTO epic_posted (guild_id, offer_key, posted_at) VALUES (?, ?, ?)",
                [(guild_id, key, now) for key in keys],
            )
        await self.execute("DELETE FROM epic_posted WHERE guild_id = ? AND posted_at < ?", (guild_id, now - 120 * 86400))

    # =========================================================================
    # AUTOMOD CONFIG REPOSITORY
    # =========================================================================

    async def get_automod_config(self, guild_id: int) -> dict[str, Any]:
        """Fetch AutoMod config, initializing defaults if necessary."""
        row = await self.fetch_one(
            "SELECT * FROM automod_config WHERE guild_id = ?", (guild_id,)
        )
        if not row:
            await self.execute(
                "INSERT OR IGNORE INTO automod_config (guild_id) VALUES (?)",
                (guild_id,),
            )
            row = await self.fetch_one(
                "SELECT * FROM automod_config WHERE guild_id = ?", (guild_id,)
            )
        return row or {"guild_id": guild_id, "enabled": 0}

    async def update_automod_config(self, guild_id: int, **kwargs: Any) -> None:
        """Update AutoMod options for a guild."""
        if not kwargs:
            return
        await self.get_automod_config(guild_id)
        columns = ", ".join(f"{key} = ?" for key in kwargs.keys())
        values = list(kwargs.values()) + [guild_id]
        await self.execute(
            f"UPDATE automod_config SET {columns} WHERE guild_id = ?", values
        )

    # =========================================================================
    # MODERATION & CASE REPOSITORY
    # =========================================================================

    async def create_mod_case(
        self,
        guild_id: int,
        user_id: int,
        moderator_id: int,
        action: str,
        reason: str | None = None,
        duration: int = 0,
        timestamp: int | None = None,
    ) -> int:
        """Create a new moderation case and return its guild-scoped case ID."""
        import time

        ts = timestamp or int(time.time())
        row = await self.fetch_one(
            "SELECT MAX(case_id) as last_case FROM mod_cases WHERE guild_id = ?",
            (guild_id,),
        )
        next_case_id = (row["last_case"] or 0) + 1 if row else 1

        await self.execute(
            """
            INSERT INTO mod_cases (guild_id, case_id, user_id, moderator_id, action, reason, duration, timestamp)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                guild_id,
                next_case_id,
                user_id,
                moderator_id,
                action,
                reason or "Nincs indoklás megadva.",
                duration,
                ts,
            ),
        )
        return next_case_id

    async def get_mod_case(self, guild_id: int, case_id: int) -> dict[str, Any] | None:
        """Retrieve a specific case by case_id within a guild."""
        return await self.fetch_one(
            "SELECT * FROM mod_cases WHERE guild_id = ? AND case_id = ?",
            (guild_id, case_id),
        )

    async def get_user_mod_history(
        self, guild_id: int, user_id: int, limit: int = 20
    ) -> list[dict[str, Any]]:
        """Retrieve moderation history for a target user in a guild."""
        return await self.fetch_all(
            "SELECT * FROM mod_cases WHERE guild_id = ? AND user_id = ? ORDER BY id DESC LIMIT ?",
            (guild_id, user_id, limit),
        )

    async def add_warning(
        self,
        guild_id: int,
        case_id: int,
        user_id: int,
        moderator_id: int,
        reason: str,
        timestamp: int,
    ) -> int:
        """Record a user warning."""
        return await self.execute(
            """
            INSERT INTO warnings (guild_id, case_id, user_id, moderator_id, reason, timestamp)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (guild_id, case_id, user_id, moderator_id, reason, timestamp),
        )

    async def get_warnings(self, guild_id: int, user_id: int) -> list[dict[str, Any]]:
        """Fetch all warnings for a user."""
        return await self.fetch_all(
            "SELECT * FROM warnings WHERE guild_id = ? AND user_id = ? ORDER BY id ASC",
            (guild_id, user_id),
        )

    async def delete_warning(self, guild_id: int, warn_id: int) -> bool:
        """Delete a single warning by its unique ID."""
        row = await self.fetch_one(
            "SELECT id FROM warnings WHERE guild_id = ? AND id = ?",
            (guild_id, warn_id),
        )
        if not row:
            return False
        await self.execute("DELETE FROM warnings WHERE id = ?", (warn_id,))
        return True

    async def clear_warnings(self, guild_id: int, user_id: int) -> int:
        """Clear all warnings for a user, returning count of deleted records."""
        warns = await self.get_warnings(guild_id, user_id)
        count = len(warns)
        if count > 0:
            await self.execute(
                "DELETE FROM warnings WHERE guild_id = ? AND user_id = ?",
                (guild_id, user_id),
            )
        return count

    # =========================================================================
    # TICKETS REPOSITORY
    # =========================================================================

    async def ticket_panel(self, guild_id: int, panel_id: int) -> dict[str, Any] | None:
        return await self.fetch_one(
            "SELECT * FROM ticket_panels WHERE guild_id=? AND id=?", (guild_id, panel_id)
        )

    async def ticket_panel_by_message(self, guild_id: int, message_id: int) -> dict[str, Any] | None:
        return await self.fetch_one(
            "SELECT * FROM ticket_panels WHERE guild_id=? AND message_id=?", (guild_id, message_id)
        )

    async def save_ticket_panel(self, guild_id: int, values: dict[str, Any], panel_id: int | None = None) -> int:
        """Persist a template without changing its published message."""
        columns = ("name", "channel_id", "title", "description", "footer", "color", "title_hu", "description_hu", "footer_hu", "categories")
        data = [values[k] for k in columns]
        if panel_id is not None:
            await self.execute(
                "UPDATE ticket_panels SET name=?, channel_id=?, title=?, description=?, "
                "footer=?, color=?, title_hu=?, description_hu=?, footer_hu=?, categories=?, updated_at=? WHERE guild_id=? AND id=?",
                (*data, int(time.time()), guild_id, panel_id),
            )
            return panel_id
        return await self.execute(
            "INSERT INTO ticket_panels (guild_id,name,channel_id,title,description,footer,color,title_hu,description_hu,footer_hu,categories,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (guild_id, *data, int(time.time()), int(time.time())),
        )

    async def set_ticket_panel_message(self, guild_id: int, panel_id: int, channel_id: int, message_id: int) -> None:
        await self.execute(
            "UPDATE ticket_panels SET published_channel_id=?, message_id=?,updated_at=? WHERE guild_id=? AND id=?",
            (channel_id, message_id, int(time.time()), guild_id, panel_id),
        )

    async def create_ticket(
        self,
        guild_id: int,
        channel_id: int,
        user_id: int,
        ticket_type: str,
    ) -> int:
        """Create ticket entry in DB and return guild-scoped ticket number."""
        import time

        row = await self.fetch_one(
            "SELECT MAX(ticket_id) as last_id FROM tickets WHERE guild_id = ?",
            (guild_id,),
        )
        next_ticket_id = (row["last_id"] or 0) + 1 if row else 1

        await self.execute(
            """
            INSERT INTO tickets (guild_id, ticket_id, channel_id, user_id, ticket_type, status, created_at)
            VALUES (?, ?, ?, ?, ?, 'open', ?)
            """,
            (guild_id, next_ticket_id, channel_id, user_id, ticket_type, int(time.time())),
        )
        return next_ticket_id

    async def get_ticket_by_channel(self, channel_id: int) -> dict[str, Any] | None:
        """Get ticket data by Discord channel ID."""
        return await self.fetch_one(
            "SELECT * FROM tickets WHERE channel_id = ?", (channel_id,)
        )

    async def get_user_open_tickets(self, guild_id: int, user_id: int) -> list[dict[str, Any]]:
        """Count active tickets for a user."""
        return await self.fetch_all(
            "SELECT * FROM tickets WHERE guild_id = ? AND user_id = ? AND status != 'closed'",
            (guild_id, user_id),
        )

    async def claim_ticket(self, channel_id: int, moderator_id: int | None) -> None:
        """Assign or unassign a moderator from a ticket."""
        status = "claimed" if moderator_id else "open"
        await self.execute(
            "UPDATE tickets SET claimed_by = ?, status = ? WHERE channel_id = ?",
            (moderator_id, status, channel_id),
        )

    async def close_ticket(self, channel_id: int, reason: str = "") -> None:
        """Mark a ticket as closed."""
        import time

        await self.execute(
            "UPDATE tickets SET status = 'closed', closed_at = ?, close_reason = ? WHERE channel_id = ?",
            (int(time.time()), reason, channel_id),
        )

    # =========================================================================
    # OPTIONAL MODULE SETTINGS, GAMES, HOLIDAYS, STATUS, SPOTIFY
    # =========================================================================

    # ---------------------------------------------------------------- marriages, Last.fm, name days
    async def get_marriage(self, guild_id: int, user_id: int) -> dict[str, Any] | None:
        """Both rows have to exist: when one of them deleted their data, the marriage is over."""
        return await self.fetch_one("SELECT a.* FROM marriages a JOIN marriages b ON b.guild_id = a.guild_id AND b.user_id = a.partner_id AND b.partner_id = a.user_id "
                                    "WHERE a.guild_id = ? AND a.user_id = ?", (guild_id, user_id))

    async def marry(self, guild_id: int, a: int, b: int, now: int) -> None:
        for one, two in ((a, b), (b, a)):
            await self.execute("INSERT OR REPLACE INTO marriages (guild_id, user_id, partner_id, since) VALUES (?, ?, ?, ?)", (guild_id, one, two, now))

    async def divorce(self, guild_id: int, user_id: int) -> bool:
        row = await self.get_marriage(guild_id, user_id)
        await self.execute("DELETE FROM marriages WHERE guild_id = ? AND (user_id = ? OR partner_id = ?)", (guild_id, user_id, user_id))
        return row is not None

    async def get_lastfm(self, user_id: int) -> str | None:
        return (await self.fetch_one("SELECT name FROM lastfm_accounts WHERE user_id = ?", (user_id,)) or {}).get("name")

    async def set_lastfm(self, user_id: int, name: str | None) -> None:
        if name:
            await self.execute("INSERT OR REPLACE INTO lastfm_accounts (user_id, name) VALUES (?, ?)", (user_id, name))
        else:
            await self.execute("DELETE FROM lastfm_accounts WHERE user_id = ?", (user_id,))

    async def set_nameday(self, guild_id: int, user_id: int, name: str | None) -> None:
        if name:
            await self.execute("INSERT OR REPLACE INTO nameday_users (guild_id, user_id, name) VALUES (?, ?, ?)", (guild_id, user_id, name))
        else:
            await self.execute("DELETE FROM nameday_users WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))

    async def nameday_users(self, guild_id: int) -> list[dict[str, Any]]:
        return await self.fetch_all("SELECT * FROM nameday_users WHERE guild_id = ?", (guild_id,))

    async def guilds_with(self, switch: str) -> list[int]:
        """Servers where an on/off value of the extras document is on. ``switch`` is always a name from our own code."""
        return [r["guild_id"] for r in await self.fetch_all("SELECT guild_id FROM guild_extras WHERE data LIKE ? OR data LIKE ?", (f'%"{switch}": 1%', f'%"{switch}": true%'))]

    # ---------------------------------------------------------------- invites
    async def save_invite_join(self, guild_id: int, user_id: int, inviter_id: int | None, code: str | None, at: int, fake: bool) -> None:
        await self.execute("INSERT OR REPLACE INTO invite_joins (guild_id, user_id, inviter_id, code, at, left_at, fake) VALUES (?, ?, ?, ?, ?, NULL, ?)", (guild_id, user_id, inviter_id, code, at, int(fake)))

    async def invite_left(self, guild_id: int, user_id: int, at: int) -> dict[str, Any] | None:
        await self.execute("UPDATE invite_joins SET left_at = ? WHERE guild_id = ? AND user_id = ?", (at, guild_id, user_id))
        return await self.get_invite_join(guild_id, user_id)

    async def get_invite_join(self, guild_id: int, user_id: int) -> dict[str, Any] | None:
        return await self.fetch_one("SELECT * FROM invite_joins WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))

    async def invite_counts(self, guild_id: int, inviter_id: int | None = None, limit: int = 100) -> list[dict[str, Any]]:
        """Per inviter: total, still here (without fakes), left, fake."""
        one = " AND inviter_id = ?" if inviter_id else ""
        return await self.fetch_all(
            "SELECT inviter_id, COUNT(*) AS total, SUM(CASE WHEN left_at IS NULL AND fake = 0 THEN 1 ELSE 0 END) AS real, SUM(CASE WHEN left_at IS NOT NULL THEN 1 ELSE 0 END) AS gone, "
            f"SUM(CASE WHEN fake = 1 AND left_at IS NULL THEN 1 ELSE 0 END) AS fake FROM invite_joins WHERE guild_id = ? AND inviter_id IS NOT NULL{one} GROUP BY inviter_id ORDER BY real DESC, total DESC LIMIT ?",
            (guild_id, *([inviter_id] if inviter_id else []), limit))

    async def reset_invites(self, guild_id: int, inviter_id: int | None = None) -> None:
        await self.execute(f"DELETE FROM invite_joins WHERE guild_id = ?{' AND inviter_id = ?' if inviter_id else ''}", (guild_id, *([inviter_id] if inviter_id else [])))

    # ---------------------------------------------------------------- daily question
    async def add_question(self, guild_id: int, user_id: int | None, text: str, answer: str | None, status: str, now: int) -> None:
        await self.execute("INSERT INTO questions (guild_id, user_id, text, answer, status, created) VALUES (?, ?, ?, ?, ?, ?)", (guild_id, user_id, text, answer, status, now))

    async def list_questions(self, guild_id: int, status: str | None = None) -> list[dict[str, Any]]:
        return await self.fetch_all(f"SELECT * FROM questions WHERE guild_id = ?{' AND status = ?' if status else ''} ORDER BY id", (guild_id, *([status] if status else [])))

    async def set_question(self, guild_id: int, question_id: int, status: str) -> None:
        await self.execute("UPDATE questions SET status = ? WHERE guild_id = ? AND id = ?", (status, guild_id, question_id))

    async def delete_question(self, guild_id: int, question_id: int) -> None:
        await self.execute("DELETE FROM questions WHERE guild_id = ? AND id = ?", (guild_id, question_id))

    async def get_question_answer(self, guild_id: int, message_id: int, user_id: int) -> dict[str, Any] | None:
        return await self.fetch_one("SELECT * FROM question_answers WHERE guild_id = ? AND message_id = ? AND user_id = ?", (guild_id, message_id, user_id))

    async def save_question_answer(self, guild_id: int, message_id: int, user_id: int, text: str, correct: bool, now: int) -> None:
        await self.execute("INSERT INTO question_answers (guild_id, message_id, user_id, text, correct, at) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(guild_id, message_id, user_id) "
                           "DO UPDATE SET text = excluded.text, correct = excluded.correct, at = excluded.at, tries = tries + 1", (guild_id, message_id, user_id, text, int(correct), now))

    async def question_answers(self, guild_id: int, message_id: int) -> list[dict[str, Any]]:
        return await self.fetch_all("SELECT * FROM question_answers WHERE guild_id = ? AND message_id = ? ORDER BY at", (guild_id, message_id))

    async def question_top(self, guild_id: int, limit: int = 10) -> list[dict[str, Any]]:
        return await self.fetch_all("SELECT user_id, SUM(correct) AS n FROM question_answers WHERE guild_id = ? GROUP BY user_id HAVING n > 0 ORDER BY n DESC LIMIT ?", (guild_id, limit))

    # ---------------------------------------------------------------- temporary roles and verification
    async def save_temp_role(self, guild_id: int, user_id: int, role_id: int, until: int, given_by: int) -> None:
        await self.execute("INSERT INTO temp_roles (guild_id, user_id, role_id, until, given_by) VALUES (?, ?, ?, ?, ?) "
                           "ON CONFLICT(guild_id, user_id, role_id) DO UPDATE SET until = excluded.until, given_by = excluded.given_by", (guild_id, user_id, role_id, until, given_by))

    async def delete_temp_role(self, guild_id: int, user_id: int, role_id: int) -> None:
        await self.execute("DELETE FROM temp_roles WHERE guild_id = ? AND user_id = ? AND role_id = ?", (guild_id, user_id, role_id))

    async def list_temp_roles(self, guild_id: int) -> list[dict[str, Any]]:
        return await self.fetch_all("SELECT * FROM temp_roles WHERE guild_id = ? ORDER BY until", (guild_id,))

    async def due_temp_roles(self, now: int) -> list[dict[str, Any]]:
        return await self.fetch_all("SELECT * FROM temp_roles WHERE until <= ? ORDER BY until LIMIT 200", (now,))

    async def verification_guilds(self) -> list[int]:
        """Servers that may kick members who don't finish in time."""
        return [r["guild_id"] for r in await self.fetch_all("SELECT guild_id FROM guild_extras WHERE data LIKE '%\"verify_kick_minutes\": %' AND data NOT LIKE '%\"verify_kick_minutes\": 0,%' AND data NOT LIKE '%\"verify_kick_minutes\": 0}%'")]

    async def get_extras(self, guild_id: int) -> dict[str, Any]:
        """Stored values only; bot.services.extras merges the defaults."""
        import json

        row = await self.fetch_one("SELECT data FROM guild_extras WHERE guild_id = ?", (guild_id,))
        try:
            data = json.loads(row["data"]) if row else {}
        except (TypeError, ValueError):
            data = {}
        return data if isinstance(data, dict) else {}

    async def update_extras(self, guild_id: int, **values: Any) -> None:
        import json

        data = {**await self.get_extras(guild_id), **values}
        await self.execute(
            "INSERT INTO guild_extras (guild_id, data) VALUES (?, ?) "
            "ON CONFLICT(guild_id) DO UPDATE SET data = excluded.data",
            (guild_id, json.dumps(data, ensure_ascii=False)))

    async def add_coins(self, guild_id: int, user_id: int, amount: int) -> None:
        await self.execute(
            "INSERT INTO economy (guild_id, user_id, wallet) VALUES (?, ?, ?) "
            "ON CONFLICT(guild_id, user_id) DO UPDATE SET wallet = wallet + excluded.wallet",
            (guild_id, user_id, amount))

    async def record_game(self, guild_id: int, user_id: int, game: str, result: str) -> None:
        """result: win | loss | draw"""
        column = {"win": "wins", "loss": "losses", "draw": "draws"}[result]
        await self.execute(
            f"INSERT INTO game_stats (guild_id, user_id, game, {column}) VALUES (?, ?, ?, 1) "
            f"ON CONFLICT(guild_id, user_id, game) DO UPDATE SET {column} = {column} + 1",
            (guild_id, user_id, game))
        if result == "win":
            await self.count_day(guild_id, user_id, "wins", 1)
            from bot.services.economy import progress
            await progress(self, guild_id, user_id, "games")

    async def game_leaderboard(self, guild_id: int, game: str | None = None, limit: int = 10) -> list[dict[str, Any]]:
        where, args = ("AND game = ?", (guild_id, game, limit)) if game else ("", (guild_id, limit))
        return await self.fetch_all(
            f"SELECT user_id, SUM(wins) AS wins, SUM(losses) AS losses, SUM(draws) AS draws FROM game_stats "
            f"WHERE guild_id = ? {where} GROUP BY user_id HAVING SUM(wins) > 0 "
            "ORDER BY wins DESC, losses ASC LIMIT ?", args)

    # ---------------------------------------------------------------- news channels
    async def list_news_feeds(self, guild_id: int | None = None) -> list[dict[str, Any]]:
        return await self.fetch_all("SELECT * FROM news_feeds" + ("" if guild_id is None else " WHERE guild_id = ?") + " ORDER BY id", () if guild_id is None else (guild_id,))

    async def get_news_feed(self, guild_id: int, feed_id: int) -> dict[str, Any] | None:
        return await self.fetch_one("SELECT * FROM news_feeds WHERE guild_id = ? AND id = ?", (guild_id, feed_id))

    async def add_news_feed(self, guild_id: int, channel_id: int, role_id: int | None, data: str) -> int:
        return await self.execute("INSERT INTO news_feeds (guild_id, channel_id, role_id, data) VALUES (?, ?, ?, ?)", (guild_id, channel_id, role_id, data))

    async def update_news_feed(self, feed_id: int, **values: Any) -> None:
        """Column names come only from our own code."""
        await self.execute(f"UPDATE news_feeds SET {', '.join(f'{k} = ?' for k in values)} WHERE id = ?", (*values.values(), feed_id))

    async def delete_news_feed(self, guild_id: int, feed_id: int) -> bool:
        found = await self.get_news_feed(guild_id, feed_id) is not None
        await self.execute("DELETE FROM news_feeds WHERE guild_id = ? AND id = ?", (guild_id, feed_id))
        return found

    # ---------------------------------------------------------------- fake permissions
    async def list_fake_permissions(self, guild_id: int | None = None) -> list[dict[str, Any]]:
        if guild_id is None:
            return await self.fetch_all("SELECT * FROM fake_permissions")
        return await self.fetch_all("SELECT * FROM fake_permissions WHERE guild_id = ?", (guild_id,))

    async def set_fake_permissions(self, guild_id: int, role_id: int, value: int) -> None:
        if value:
            await self.execute("INSERT INTO fake_permissions (guild_id, role_id, permissions) VALUES (?, ?, ?) "
                               "ON CONFLICT(guild_id, role_id) DO UPDATE SET permissions = excluded.permissions", (guild_id, role_id, value))
        else:
            await self.execute("DELETE FROM fake_permissions WHERE guild_id = ? AND role_id = ?", (guild_id, role_id))

    # ---------------------------------------------------------------- the bot itself
    async def get_state(self, name: str) -> dict[str, Any] | None:
        import json

        row = await self.fetch_one("SELECT data FROM bot_state WHERE name = ?", (name,))
        try:
            data = json.loads(row["data"]) if row else None
        except (TypeError, ValueError):
            data = None
        return data if isinstance(data, dict) else None

    async def set_state(self, name: str, data: dict[str, Any]) -> None:
        import json

        await self.execute("INSERT INTO bot_state (name, data) VALUES (?, ?) ON CONFLICT(name) DO UPDATE SET data = excluded.data",
                           (name, json.dumps(data, ensure_ascii=False)))

    async def count_command(self, command: str) -> None:
        await self.execute("INSERT INTO command_usage (day, command, uses) VALUES (date('now'), ?, 1) ON CONFLICT(day, command) DO UPDATE SET uses = uses + 1", (command,))

    async def top_commands(self, limit: int = 10) -> list[dict[str, Any]]:
        return await self.fetch_all("SELECT command AS name, SUM(uses) AS uses FROM command_usage WHERE command NOT LIKE 'owner%' GROUP BY command ORDER BY uses DESC, command LIMIT ?", (limit,))

    async def command_usage(self, days: int = 30) -> dict[str, list[dict[str, Any]]]:
        since = (f"-{days - 1} days",)
        return {"commands": await self.fetch_all("SELECT command, SUM(uses) AS uses FROM command_usage WHERE day >= date('now', ?) GROUP BY command ORDER BY uses DESC, command LIMIT 25", since),
                "days": await self.fetch_all("SELECT day, SUM(uses) AS uses FROM command_usage WHERE day >= date('now', ?) GROUP BY day ORDER BY day", since)}

    # ---------------------------------------------------------------- leaderboards on the website
    BOARDS = {"xp": ("levels", "level * 1000000000 + xp", "level > 0 OR xp > 0"), "coins": ("economy", "wallet + bank", "wallet + bank > 0"),
              "messages": ("user_stats", "message_count", "message_count > 0"), "voice": ("user_stats", "voice_seconds", "voice_seconds > 0")}

    def _board_sql(self, kind: str, guild_id: int | None) -> tuple[str, tuple[int, ...]]:
        """(sub-query with user_id and score, its parameters). Without a server: sums."""
        if kind == "wins":
            table, score, where = "game_stats", "wins", "wins > 0"
        else:
            table, score, where = self.BOARDS[kind]
        if guild_id:
            return f"SELECT user_id, SUM({score}) AS score FROM {table} WHERE guild_id = ? AND ({where}) GROUP BY user_id", (guild_id,)
        return (f"SELECT user_id, SUM({score}) AS score FROM {table} WHERE ({where}) GROUP BY user_id"), ()

    async def board(self, kind: str, guild_id: int | None = None, limit: int = 50) -> list[dict[str, Any]]:
        source, args = self._board_sql(kind, guild_id)
        return await self.fetch_all(f"{source} ORDER BY score DESC, user_id LIMIT ?", (*args, limit))

    async def recent_board(self, kind: str, guild_id: int, since: str, limit: int, until: str = "9999-12-31") -> list[dict[str, Any]]:
        """XP, messages, voice time or wins between two days (YYYY-MM-DD, UTC)."""
        column = {"xp": "xp", "messages": "message_count", "voice": "voice_seconds", "wins": "wins"}[kind]
        return await self.fetch_all(f"SELECT user_id, SUM({column}) AS score FROM daily_user_stats WHERE guild_id = ? AND date BETWEEN ? AND ? "
                                    f"GROUP BY user_id HAVING SUM({column}) > 0 ORDER BY score DESC, user_id LIMIT ?", (guild_id, since, until, limit))

    async def count_day(self, guild_id: int, user_id: int, column: str, amount: int) -> None:
        """``column``: xp or wins"""
        if column not in ("xp", "wins"):
            raise ValueError(column)
        await self.execute(f"INSERT INTO daily_user_stats (guild_id, user_id, date, {column}) VALUES (?, ?, date('now'), ?) "
                           f"ON CONFLICT(guild_id, user_id, date) DO UPDATE SET {column} = {column} + excluded.{column}", (guild_id, user_id, amount))

    async def ticket_staff_stats(self, guild_id: int) -> list[dict[str, Any]]:
        return await self.fetch_all(
            "SELECT claimed_by AS user_id, COUNT(*) AS handled, AVG(rating) AS rating, COUNT(rating) AS ratings "
            "FROM tickets WHERE guild_id = ? AND claimed_by IS NOT NULL GROUP BY claimed_by "
            "ORDER BY handled DESC LIMIT 10", (guild_id,))

    # =========================================================================
    # PRIVACY & DATA REMOVAL
    # =========================================================================

    # What /deletedata erases. Warnings, cases, mutes and tickets stay: the servers' moderators need them.
    PERSONAL_TABLES = ("levels", "economy", "inventories", "reminders", "birthdays", "game_stats", "temp_roles", "verified",
                       "marriages", "lastfm_accounts", "nameday_users", "invite_joins", "questions", "question_answers", "user_stats", "daily_user_stats",
                       "arcade_stats", "eco_state", "zoo")
    SECRET_COLUMNS = ("encrypted", "token", "secret", "payload")

    async def get_user_data_summary(self, user_id: int) -> dict[str, Any]:
        """Aggregate all records associated with a user across all guilds."""
        async def count(sql: str) -> int:
            return int((await self.fetch_one(f"SELECT COUNT(*) AS n FROM {sql}", (user_id,)) or {}).get("n") or 0)

        return {
            "user_id": user_id,
            "warnings_count": await count("warnings WHERE user_id = ?"),
            "mod_cases_count": await count("mod_cases WHERE user_id = ?"),
            "tickets_count": await count("tickets WHERE user_id = ?"),
            "reminders_count": await count("reminders WHERE completed = 0 AND user_id = ?"),
            "levels": await self.fetch_all("SELECT guild_id, level, xp FROM levels WHERE user_id = ?", (user_id,)),
            "economy": await self.fetch_all("SELECT guild_id, wallet, bank FROM economy WHERE user_id = ?", (user_id,)),
            "birthdays": await self.fetch_all("SELECT guild_id, month, day FROM birthdays WHERE user_id = ?", (user_id,)),
            "activity": await self.fetch_all(
                "SELECT guild_id, message_count, voice_seconds FROM user_stats WHERE user_id = ?", (user_id,)),
            "games": await self.fetch_all("SELECT * FROM game_stats WHERE user_id = ?", (user_id,)),
        }

    async def export_user_data(self, user_id: int) -> dict[str, list[dict[str, Any]]]:
        """Every row about this user in every table that has a user column. Access tokens are replaced by a note."""
        out: dict[str, list[dict[str, Any]]] = {}
        for table in await self.fetch_all("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"):
            columns = {c["name"] for c in await self.fetch_all(f"PRAGMA table_info({table['name']})")}
            column = next((c for c in ("user_id", "requester_id", "author_id") if c in columns), None)
            if column is None:
                continue
            rows = await self.fetch_all(f"SELECT * FROM {table['name']} WHERE {column} = ? LIMIT 20000", (user_id,))
            if rows:
                out[table["name"]] = [{k: ("(hidden)" if v and any(s in k for s in self.SECRET_COLUMNS) else
                                           str(v) if isinstance(v, int) and v > 10**15 else v) for k, v in row.items()} for row in rows]
        return out

    async def delete_user_personal_data(self, user_id: int) -> dict[str, int]:
        """Erase non-moderation personal data."""
        done = {t: await self.execute(f"DELETE FROM {t} WHERE user_id = ?", (user_id,)) for t in self.PERSONAL_TABLES}
        await self.execute("DELETE FROM voice_sessions WHERE user_id = ? AND is_active = 0", (user_id,))
        await self.execute("UPDATE music_stats SET requester_id = NULL WHERE requester_id = ?", (user_id,))
        await self.execute("UPDATE bump_history SET user_id = NULL WHERE user_id = ?", (user_id,))
        return done

    # =========================================================================
    # DISBOARD BUMP TRACKER REPOSITORY
    # =========================================================================

    async def get_bump_settings(self, guild_id: int) -> dict[str, Any]:
        """Fetch bump settings for a guild, initializing defaults if missing."""
        row = await self.fetch_one(
            "SELECT * FROM bump_settings WHERE guild_id = ?", (guild_id,)
        )
        if not row:
            await self.execute(
                "INSERT OR IGNORE INTO bump_settings (guild_id, enabled, grace_minutes) VALUES (?, 0, 15)",
                (guild_id,),
            )
            row = await self.fetch_one(
                "SELECT * FROM bump_settings WHERE guild_id = ?", (guild_id,)
            )
        return row or {
            "guild_id": guild_id,
            "enabled": 0,
            "channel_id": None,
            "ping_role_id": None,
            "grace_minutes": 15,
        }

    async def update_bump_settings(self, guild_id: int, **kwargs: Any) -> None:
        """Update arbitrary bump settings for a guild."""
        if not kwargs:
            return
        await self.get_bump_settings(guild_id)
        columns = ", ".join(f"{key} = ?" for key in kwargs.keys())
        values = list(kwargs.values()) + [guild_id]
        await self.execute(
            f"UPDATE bump_settings SET {columns} WHERE guild_id = ?", values
        )

    async def get_bump_stats(self, guild_id: int) -> dict[str, Any]:
        """Fetch bump statistics for a guild, creating default if missing."""
        row = await self.fetch_one(
            "SELECT * FROM bump_stats WHERE guild_id = ?", (guild_id,)
        )
        if not row:
            await self.execute(
                "INSERT OR IGNORE INTO bump_stats (guild_id) VALUES (?)",
                (guild_id,),
            )
            row = await self.fetch_one(
                "SELECT * FROM bump_stats WHERE guild_id = ?", (guild_id,)
            )
        return row or {
            "guild_id": guild_id,
            "current_streak": 0,
            "best_streak": 0,
            "total_bumps": 0,
            "last_bump_at": None,
            "next_bump_at": None,
            "reminder_sent": 0,
            "last_bumper_id": None,
        }

    async def record_bump(
        self,
        guild_id: int,
        user_id: int | None,
        bumped_at: int,
        grace_minutes: int = 15,
    ) -> dict[str, Any]:
        """
        Record a successful DISBOARD bump.
        Recalculates streak (2 hours + grace_minutes window), best streak, total bumps,
        schedules next bump at (bumped_at + 7200), and records to history.
        """
        stats = await self.get_bump_stats(guild_id)
        prev_streak = stats.get("current_streak") or 0
        last_bump = stats.get("last_bump_at")
        cooldown_window = 7200 + (grace_minutes * 60)
        streak_broken = False

        if not last_bump or last_bump == 0:
            new_streak = 1
        else:
            elapsed = bumped_at - last_bump
            if elapsed <= cooldown_window:
                new_streak = prev_streak + 1
            else:
                new_streak = 1
                if prev_streak > 1:
                    streak_broken = True

        new_best = max(stats.get("best_streak") or 0, new_streak)
        new_total = (stats.get("total_bumps") or 0) + 1
        next_bump_at = bumped_at + 7200

        await self.execute(
            """
            UPDATE bump_stats
            SET current_streak = ?, best_streak = ?, total_bumps = ?,
                last_bump_at = ?, next_bump_at = ?, reminder_sent = 0, last_bumper_id = ?
            WHERE guild_id = ?
            """,
            (new_streak, new_best, new_total, bumped_at, next_bump_at, user_id, guild_id),
        )

        await self.execute(
            "INSERT INTO bump_history (guild_id, user_id, bumped_at) VALUES (?, ?, ?)",
            (guild_id, user_id, bumped_at),
        )

        return {
            "current_streak": new_streak,
            "best_streak": new_best,
            "total_bumps": new_total,
            "last_bump_at": bumped_at,
            "next_bump_at": next_bump_at,
            "user_id": user_id,
            "streak_broken": streak_broken,
            "prev_streak": prev_streak,
        }

    async def reset_bump_stats(self, guild_id: int, reset_type: str) -> None:
        """Reset current_streak or all_stats for a guild."""
        if reset_type == "current_streak":
            await self.execute(
                "UPDATE bump_stats SET current_streak = 0 WHERE guild_id = ?",
                (guild_id,),
            )
        elif reset_type == "all_stats":
            await self.execute(
                """
                UPDATE bump_stats
                SET current_streak = 0, best_streak = 0, total_bumps = 0,
                    last_bump_at = NULL, next_bump_at = NULL, reminder_sent = 0, last_bumper_id = NULL
                WHERE guild_id = ?
                """,
                (guild_id,),
            )

    async def mark_bump_reminder_sent(self, guild_id: int) -> None:
        """Mark the reminder for the current bump cycle as sent."""
        await self.execute(
            "UPDATE bump_stats SET reminder_sent = 1 WHERE guild_id = ?",
            (guild_id,),
        )

    async def get_pending_bump_reminders(self, now: int) -> list[dict[str, Any]]:
        """Fetch active guilds where reminder is due and not yet sent."""
        query = """
            SELECT
                s.guild_id,
                s.channel_id,
                s.ping_role_id,
                st.current_streak,
                st.best_streak,
                st.total_bumps,
                st.next_bump_at
            FROM bump_stats st
            JOIN bump_settings s ON st.guild_id = s.guild_id
            WHERE s.enabled = 1
              AND st.reminder_sent = 0
              AND st.next_bump_at IS NOT NULL
              AND st.next_bump_at <= ?
        """
        return await self.fetch_all(query, (now,))

    async def is_bump_message_processed(self, message_id: int) -> bool:
        """Check if a DISBOARD message has already been processed."""
        row = await self.fetch_one(
            "SELECT message_id FROM bump_processed_messages WHERE message_id = ?",
            (message_id,),
        )
        return row is not None

    async def mark_bump_message_processed(self, message_id: int) -> None:
        """Store processed DISBOARD message ID to prevent duplicate handling."""
        import time
        await self.execute(
            "INSERT OR IGNORE INTO bump_processed_messages (message_id, processed_at) VALUES (?, ?)",
            (message_id, int(time.time())),
        )

    # =========================================================================
    # MUSIC SETTINGS REPOSITORY
    # =========================================================================

    _MUSIC_DEFAULTS: dict = {
        "default_volume": 75,
        "dj_role_id": None,
        "dj_only": 0,
        "autoplay": 0,
        "stay_247": 0,
        "announce_channel_id": None,
    }

    async def get_music_settings(self, guild_id: int) -> dict:
        """Fetch music settings for a guild, auto-creating defaults if missing."""
        row = await self.fetch_one(
            "SELECT * FROM music_settings WHERE guild_id = ?",
            (guild_id,),
        )
        if row:
            return row
        await self.execute(
            "INSERT OR IGNORE INTO music_settings (guild_id) VALUES (?)",
            (guild_id,),
        )
        return {"guild_id": guild_id, **self._MUSIC_DEFAULTS}

    async def update_music_settings(self, guild_id: int, updates: dict) -> None:
        """Update music settings for a guild with a dictionary of key=value pairs."""
        if not updates:
            return
        await self.get_music_settings(guild_id)  # ensure row exists
        set_clause = ", ".join(f"{k} = ?" for k in updates)
        values = list(updates.values()) + [guild_id]
        await self.execute(
            f"UPDATE music_settings SET {set_clause} WHERE guild_id = ?",
            values,
        )

    # =========================================================================
    # WALLET HELPERS (games / explore)
    # =========================================================================

    async def spend(self, guild_id: int, user_id: int, amount: int) -> bool:
        """Atomically take `amount` from the wallet; False when the balance is too low."""
        if not self._conn:
            raise RuntimeError("Adatbázis nincs csatlakoztatva!")
        await self.execute("INSERT OR IGNORE INTO economy (guild_id, user_id) VALUES (?, ?)", (guild_id, user_id))
        async with self._conn.execute(
            "UPDATE economy SET wallet = wallet - ? WHERE guild_id = ? AND user_id = ? AND wallet >= ?",
            (amount, guild_id, user_id, amount),
        ) as cur:
            await self._conn.commit()
            return cur.rowcount == 1

    async def credit(self, guild_id: int, user_id: int, amount: int) -> None:
        await self.execute(
            "INSERT INTO economy (guild_id, user_id, wallet) VALUES (?, ?, ?) "
            "ON CONFLICT(guild_id, user_id) DO UPDATE SET wallet = wallet + excluded.wallet",
            (guild_id, user_id, amount),
        )

    async def wallet(self, guild_id: int, user_id: int) -> int:
        row = await self.fetch_one("SELECT wallet FROM economy WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
        return row["wallet"] if row else 0

    async def record_arcade(self, guild_id: int, user_id: int, coins: int, back: int, won: bool) -> None:
        """One finished game: how many coins went in and how many came back."""
        await self.execute(
            "INSERT INTO arcade_stats (guild_id, user_id, games, wins, wagered, profit, biggest_win) VALUES (?, ?, 1, ?, ?, ?, ?) "
            "ON CONFLICT(guild_id, user_id) DO UPDATE SET games = games + 1, wins = wins + excluded.wins, wagered = wagered + excluded.wagered, "
            "profit = profit + excluded.profit, biggest_win = MAX(biggest_win, excluded.biggest_win)",
            (guild_id, user_id, int(won), coins, back - coins, max(back - coins, 0)),
        )

    async def get_language(self, guild_id: int | None, channel_id: int | None = None) -> str:
        """The language of the server. (Until 1.5.0 a channel could have its own; ``channel_id`` is still accepted.)"""
        if not guild_id:   # the bot on somebody's own account: the language of that person's Discord
            return viewer.get() or "en"
        known = self._languages.get(guild_id)
        if known is None:
            row = await self.fetch_one("SELECT language FROM guild_settings WHERE guild_id = ?", (guild_id,))
            known = self._languages[guild_id] = (row or {}).get("language") or "en"
        return known

    # =========================================================================
    # BOOST ALERTS & CHANGELOG
    # =========================================================================

    # =========================================================================
    # STATISTICS REPOSITORY
    # =========================================================================

    async def record_message_batch(self, batch: list[Any]) -> None:
        """Batch record message statistics across user, guild, channel, and daily tables."""
        if not batch or not self._conn:
            return
        from datetime import datetime, timezone
        now_dt = datetime.now(timezone.utc)
        now_ts = int(now_dt.timestamp())
        today_str = now_dt.strftime("%Y-%m-%d")

        user_map: dict[tuple[int, int], int] = {}
        guild_map: dict[int, int] = {}
        channel_map: dict[tuple[int, int], int] = {}
        daily_user_map: dict[tuple[int, int, str], int] = {}
        daily_guild_map: dict[tuple[int, str], int] = {}

        for item in batch:
            if isinstance(item, dict):
                gid = item["guild_id"]
                uid = item["user_id"]
                cid = item["channel_id"]
                created_at = item.get("created_at")
                cnt = item.get("count", 1)
                if isinstance(created_at, datetime):
                    d_str = created_at.strftime("%Y-%m-%d")
                elif isinstance(created_at, str):
                    d_str = created_at[:10]
                else:
                    d_str = today_str
            elif isinstance(item, (tuple, list)):
                if len(item) == 5:
                    gid, uid, cid, d_str, cnt = item
                elif len(item) == 4:
                    gid, uid, cid, d_str = item
                    cnt = 1
                elif len(item) == 3:
                    gid, uid, cid = item
                    d_str = today_str
                    cnt = 1
                else:
                    continue
            else:
                continue

            user_map[(gid, uid)] = user_map.get((gid, uid), 0) + cnt
            guild_map[gid] = guild_map.get(gid, 0) + cnt
            channel_map[(gid, cid)] = channel_map.get((gid, cid), 0) + cnt
            daily_user_map[(gid, uid, d_str)] = daily_user_map.get((gid, uid, d_str), 0) + cnt
            daily_guild_map[(gid, d_str)] = daily_guild_map.get((gid, d_str), 0) + cnt

        # 1. user_stats
        user_params = [(gid, uid, cnt, now_ts, now_ts) for (gid, uid), cnt in user_map.items()]
        await self._conn.executemany(
            """
            INSERT INTO user_stats (guild_id, user_id, message_count, first_seen, last_seen)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(guild_id, user_id) DO UPDATE SET
                message_count = message_count + excluded.message_count,
                last_seen = excluded.last_seen;
            """,
            user_params,
        )

        # 2. guild_stats
        guild_params = [(gid, cnt, now_ts, now_ts) for gid, cnt in guild_map.items()]
        await self._conn.executemany(
            """
            INSERT INTO guild_stats (guild_id, total_messages, first_tracked, last_tracked)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(guild_id) DO UPDATE SET
                total_messages = total_messages + excluded.total_messages,
                last_tracked = excluded.last_tracked;
            """,
            guild_params,
        )

        # 3. channel_stats
        channel_params = [(gid, cid, cnt, now_ts) for (gid, cid), cnt in channel_map.items()]
        await self._conn.executemany(
            """
            INSERT INTO channel_stats (guild_id, channel_id, message_count, last_active)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(guild_id, channel_id) DO UPDATE SET
                message_count = message_count + excluded.message_count,
                last_active = excluded.last_active;
            """,
            channel_params,
        )

        # 4. daily_user_stats
        daily_user_params = [(gid, uid, dt, cnt) for (gid, uid, dt), cnt in daily_user_map.items()]
        await self._conn.executemany(
            """
            INSERT INTO daily_user_stats (guild_id, user_id, date, message_count)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(guild_id, user_id, date) DO UPDATE SET
                message_count = message_count + excluded.message_count;
            """,
            daily_user_params,
        )

        # 5. daily_guild_stats
        daily_guild_params = [(gid, dt, cnt) for (gid, dt), cnt in daily_guild_map.items()]
        await self._conn.executemany(
            """
            INSERT INTO daily_guild_stats (guild_id, date, message_count)
            VALUES (?, ?, ?)
            ON CONFLICT(guild_id, date) DO UPDATE SET
                message_count = message_count + excluded.message_count;
            """,
            daily_guild_params,
        )

        await self._conn.commit()

    async def record_voice_session(
        self,
        guild_id: int,
        user_id: int,
        channel_id: int,
        joined_at: Any = None,
        left_at: Any = None,
        duration_seconds: int | None = None,
        date_str: str | None = None,
        now_ts: int | None = None,
    ) -> None:
        """Record completed voice session duration across user, guild, channel, and daily stats."""
        if not self._conn:
            return
        import time
        from datetime import datetime, timezone

        # Handle legacy positional: (guild_id, user_id, channel_id, duration_seconds, date_str, now_ts)
        if isinstance(joined_at, (int, float)) and isinstance(left_at, str):
            dur = int(joined_at)
            d_str = left_at
            n_ts = int(duration_seconds) if duration_seconds is not None else int(time.time())
            j_ts = n_ts - dur
        else:
            j_dt = joined_at
            l_dt = left_at or datetime.now(timezone.utc)

            if isinstance(j_dt, datetime):
                j_ts = int(j_dt.timestamp())
            elif isinstance(j_dt, (int, float)):
                j_ts = int(j_dt)
            else:
                j_ts = int(time.time())

            if isinstance(l_dt, datetime):
                n_ts = int(l_dt.timestamp())
                d_str = l_dt.strftime("%Y-%m-%d")
            elif isinstance(l_dt, (int, float)):
                n_ts = int(l_dt)
                d_str = datetime.fromtimestamp(n_ts, tz=timezone.utc).strftime("%Y-%m-%d")
            else:
                n_ts = int(time.time())
                d_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")

            if duration_seconds is not None:
                dur = int(duration_seconds)
            else:
                dur = max(0, n_ts - j_ts)

            if date_str:
                d_str = date_str
            if now_ts:
                n_ts = now_ts

        duration_seconds = dur
        date_str = d_str
        now_ts = n_ts
        joined_at_ts = j_ts

        if duration_seconds <= 0:
            return

        # 1. user_stats
        await self._conn.execute(
            """
            INSERT INTO user_stats (guild_id, user_id, voice_seconds, first_seen, last_seen)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(guild_id, user_id) DO UPDATE SET
                voice_seconds = voice_seconds + excluded.voice_seconds,
                last_seen = excluded.last_seen;
            """,
            (guild_id, user_id, duration_seconds, joined_at_ts, now_ts),
        )

        # 2. guild_stats
        await self._conn.execute(
            """
            INSERT INTO guild_stats (guild_id, total_voice_seconds, first_tracked, last_tracked)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(guild_id) DO UPDATE SET
                total_voice_seconds = total_voice_seconds + excluded.total_voice_seconds,
                last_tracked = excluded.last_tracked;
            """,
            (guild_id, duration_seconds, joined_at_ts, now_ts),
        )

        # 3. channel_stats
        await self._conn.execute(
            """
            INSERT INTO channel_stats (guild_id, channel_id, voice_seconds, last_active)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(guild_id, channel_id) DO UPDATE SET
                voice_seconds = voice_seconds + excluded.voice_seconds,
                last_active = excluded.last_active;
            """,
            (guild_id, channel_id, duration_seconds, now_ts),
        )

        # 4. daily_user_stats
        await self._conn.execute(
            """
            INSERT INTO daily_user_stats (guild_id, user_id, date, voice_seconds)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(guild_id, user_id, date) DO UPDATE SET
                voice_seconds = voice_seconds + excluded.voice_seconds;
            """,
            (guild_id, user_id, date_str, duration_seconds),
        )

        # 5. daily_guild_stats
        await self._conn.execute(
            """
            INSERT INTO daily_guild_stats (guild_id, date, voice_seconds)
            VALUES (?, ?, ?)
            ON CONFLICT(guild_id, date) DO UPDATE SET
                voice_seconds = voice_seconds + excluded.voice_seconds;
            """,
            (guild_id, date_str, duration_seconds),
        )

        # 6. voice_sessions history
        await self._conn.execute(
            """
            INSERT INTO voice_sessions (guild_id, user_id, channel_id, joined_at, left_at, duration_seconds, is_active)
            VALUES (?, ?, ?, ?, ?, ?, 0);
            """,
            (guild_id, user_id, channel_id, joined_at_ts, now_ts, duration_seconds),
        )

        await self._conn.commit()

    async def record_music_track(
        self,
        guild_id: int,
        requester_id: int | None,
        title: str,
        artist: str,
        source: str,
        duration_seconds: int = 0,
        actually_played_seconds: int = 0,
        status: str = "completed",
        now_ts: int | None = None,
        date_str: str | None = None,
        duration: int | None = None,
    ) -> None:
        """Record music playback statistics."""
        if not self._conn:
            return
        import time
        from datetime import datetime, timezone
        now_ts = now_ts or int(time.time())
        date_str = date_str or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if duration is not None and duration_seconds == 0:
            duration_seconds = duration

        # Insert history entry into music_stats
        await self._conn.execute(
            """
            INSERT INTO music_stats (
                guild_id, requester_id, title, artist, source,
                duration_seconds, actually_played_seconds, status, requested_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                guild_id, requester_id, title, artist, source,
                duration_seconds, actually_played_seconds, status, now_ts
            ),
        )

        # If track completed or skipped with playback > 0, count as played track
        if status in ("completed", "skipped") and actually_played_seconds > 0:
            # guild_stats
            await self._conn.execute(
                """
                INSERT INTO guild_stats (guild_id, total_tracks_played, total_music_seconds, first_tracked, last_tracked)
                VALUES (?, 1, ?, ?, ?)
                ON CONFLICT(guild_id) DO UPDATE SET
                    total_tracks_played = total_tracks_played + 1,
                    total_music_seconds = total_music_seconds + excluded.total_music_seconds,
                    last_tracked = excluded.last_tracked;
                """,
                (guild_id, actually_played_seconds, now_ts, now_ts),
            )

            # daily_guild_stats
            await self._conn.execute(
                """
                INSERT INTO daily_guild_stats (guild_id, date, tracks_played, music_seconds)
                VALUES (?, ?, 1, ?)
                ON CONFLICT(guild_id, date) DO UPDATE SET
                    tracks_played = tracks_played + 1,
                    music_seconds = music_seconds + excluded.music_seconds;
                """,
                (guild_id, date_str, actually_played_seconds),
            )

            # User stats if requester present
            if requester_id:
                await self._conn.execute(
                    """
                    INSERT INTO user_stats (guild_id, user_id, music_listened_seconds, first_seen, last_seen)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(guild_id, user_id) DO UPDATE SET
                        music_listened_seconds = music_listened_seconds + excluded.music_listened_seconds,
                        last_seen = excluded.last_seen;
                    """,
                    (guild_id, requester_id, actually_played_seconds, now_ts, now_ts),
                )
                await self._conn.execute(
                    """
                    INSERT INTO daily_user_stats (guild_id, user_id, date, music_listened_seconds)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(guild_id, user_id, date) DO UPDATE SET
                        music_listened_seconds = music_listened_seconds + excluded.music_listened_seconds;
                    """,
                    (guild_id, requester_id, date_str, actually_played_seconds),
                )

        await self._conn.commit()

    async def record_track_requested(
        self,
        guild_id: int,
        user_id: int,
        count: int = 1,
        date_str: str | None = None,
        now_ts: int | None = None,
    ) -> None:
        """Increment tracks_requested for user."""
        if count <= 0 or not self._conn:
            return
        import time
        from datetime import datetime, timezone
        now_ts = now_ts or int(time.time())
        date_str = date_str or datetime.now(timezone.utc).strftime("%Y-%m-%d")

        await self._conn.execute(
            """
            INSERT INTO user_stats (guild_id, user_id, tracks_requested, first_seen, last_seen)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(guild_id, user_id) DO UPDATE SET
                tracks_requested = tracks_requested + excluded.tracks_requested,
                last_seen = excluded.last_seen;
            """,
            (guild_id, user_id, count, now_ts, now_ts),
        )
        await self._conn.execute(
            """
            INSERT INTO daily_user_stats (guild_id, user_id, date, tracks_requested)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(guild_id, user_id, date) DO UPDATE SET
                tracks_requested = tracks_requested + excluded.tracks_requested;
            """,
            (guild_id, user_id, date_str, count),
        )
        await self._conn.commit()

    async def record_user_skip(
        self,
        guild_id: int,
        user_id: int,
        count: int = 1,
        date_str: str | None = None,
        now_ts: int | None = None,
    ) -> None:
        """Increment skips_used for user."""
        if count <= 0 or not self._conn:
            return
        import time
        from datetime import datetime, timezone
        now_ts = now_ts or int(time.time())
        date_str = date_str or datetime.now(timezone.utc).strftime("%Y-%m-%d")

        await self._conn.execute(
            """
            INSERT INTO user_stats (guild_id, user_id, skips_used, first_seen, last_seen)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(guild_id, user_id) DO UPDATE SET
                skips_used = skips_used + excluded.skips_used,
                last_seen = excluded.last_seen;
            """,
            (guild_id, user_id, count, now_ts, now_ts),
        )
        await self._conn.execute(
            """
            INSERT INTO daily_user_stats (guild_id, user_id, date, skips_used)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(guild_id, user_id, date) DO UPDATE SET
                skips_used = skips_used + excluded.skips_used;
            """,
            (guild_id, user_id, date_str, count),
        )
        await self._conn.commit()

    async def get_user_stats(self, guild_id: int, user_id: int, period: str = "all") -> dict[str, Any]:
        """Fetch statistics for a user in a guild, optionally filtered by period ('today', '7d', '30d', 'all')."""
        from datetime import datetime, timezone, timedelta
        today = datetime.now(timezone.utc).date()
        cutoff_date: str | None = None
        if period in ("today", "ma"):
            cutoff_date = today.strftime("%Y-%m-%d")
        elif period in ("7d", "7 nap"):
            cutoff_date = (today - timedelta(days=6)).strftime("%Y-%m-%d")
        elif period in ("30d", "30 nap"):
            cutoff_date = (today - timedelta(days=29)).strftime("%Y-%m-%d")

        all_time = await self.fetch_one(
            "SELECT * FROM user_stats WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        ) or {}

        if cutoff_date is None:
            return {
                "message_count": all_time.get("message_count", 0),
                "voice_seconds": all_time.get("voice_seconds", 0),
                "tracks_requested": all_time.get("tracks_requested", 0),
                "skips_used": all_time.get("skips_used", 0),
                "music_listened_seconds": all_time.get("music_listened_seconds", 0),
                "first_seen": all_time.get("first_seen"),
                "last_seen": all_time.get("last_seen"),
            }

        row = await self.fetch_one(
            """
            SELECT
                COALESCE(SUM(message_count), 0) AS message_count,
                COALESCE(SUM(voice_seconds), 0) AS voice_seconds,
                COALESCE(SUM(tracks_requested), 0) AS tracks_requested,
                COALESCE(SUM(skips_used), 0) AS skips_used,
                COALESCE(SUM(music_listened_seconds), 0) AS music_listened_seconds
            FROM daily_user_stats
            WHERE guild_id = ? AND user_id = ? AND date >= ?
            """,
            (guild_id, user_id, cutoff_date),
        )
        return {
            "message_count": row.get("message_count", 0) if row else 0,
            "voice_seconds": row.get("voice_seconds", 0) if row else 0,
            "tracks_requested": row.get("tracks_requested", 0) if row else 0,
            "skips_used": row.get("skips_used", 0) if row else 0,
            "music_listened_seconds": row.get("music_listened_seconds", 0) if row else 0,
            "first_seen": all_time.get("first_seen"),
            "last_seen": all_time.get("last_seen"),
        }

    async def get_server_stats(self, guild_id: int, period: str = "all") -> dict[str, Any]:
        """Fetch statistics for a guild, optionally filtered by period."""
        from datetime import datetime, timezone, timedelta
        today = datetime.now(timezone.utc).date()
        today_str = today.strftime("%Y-%m-%d")
        cutoff_date: str | None = None
        if period in ("today", "ma"):
            cutoff_date = today_str
        elif period in ("7d", "7 nap"):
            cutoff_date = (today - timedelta(days=6)).strftime("%Y-%m-%d")
        elif period in ("30d", "30 nap"):
            cutoff_date = (today - timedelta(days=29)).strftime("%Y-%m-%d")

        today_row = await self.fetch_one(
            "SELECT * FROM daily_guild_stats WHERE guild_id = ? AND date = ?",
            (guild_id, today_str),
        ) or {}

        if cutoff_date is None:
            totals = await self.fetch_one(
                "SELECT * FROM guild_stats WHERE guild_id = ?",
                (guild_id,),
            ) or {}
            total_messages = totals.get("total_messages", 0)
            total_voice_seconds = totals.get("total_voice_seconds", 0)
            total_tracks_played = totals.get("total_tracks_played", 0)
            total_music_seconds = totals.get("total_music_seconds", 0)

            top_user = await self.fetch_one(
                "SELECT user_id, message_count FROM user_stats WHERE guild_id = ? AND message_count > 0 ORDER BY message_count DESC LIMIT 1",
                (guild_id,),
            )
        else:
            period_row = await self.fetch_one(
                """
                SELECT
                    COALESCE(SUM(message_count), 0) AS total_messages,
                    COALESCE(SUM(voice_seconds), 0) AS total_voice_seconds,
                    COALESCE(SUM(tracks_played), 0) AS total_tracks_played,
                    COALESCE(SUM(music_seconds), 0) AS total_music_seconds
                FROM daily_guild_stats
                WHERE guild_id = ? AND date >= ?
                """,
                (guild_id, cutoff_date),
            ) or {}
            total_messages = period_row.get("total_messages", 0)
            total_voice_seconds = period_row.get("total_voice_seconds", 0)
            total_tracks_played = period_row.get("total_tracks_played", 0)
            total_music_seconds = period_row.get("total_music_seconds", 0)

            top_user = await self.fetch_one(
                """
                SELECT user_id, SUM(message_count) AS message_count
                FROM daily_user_stats
                WHERE guild_id = ? AND date >= ?
                GROUP BY user_id
                ORDER BY message_count DESC LIMIT 1
                """,
                (guild_id, cutoff_date),
            )

        top_text_channel = await self.fetch_one(
            "SELECT channel_id, message_count FROM channel_stats WHERE guild_id = ? AND message_count > 0 ORDER BY message_count DESC LIMIT 1",
            (guild_id,),
        )
        top_voice_channel = await self.fetch_one(
            "SELECT channel_id, voice_seconds FROM channel_stats WHERE guild_id = ? AND voice_seconds > 0 ORDER BY voice_seconds DESC LIMIT 1",
            (guild_id,),
        )

        return {
            "total_messages": total_messages,
            "today_messages": today_row.get("message_count", 0),
            "total_voice_seconds": total_voice_seconds,
            "today_voice_seconds": today_row.get("voice_seconds", 0),
            "total_tracks_played": total_tracks_played,
            "total_music_seconds": total_music_seconds,
            "top_user_id": top_user["user_id"] if top_user else None,
            "top_user_messages": top_user["message_count"] if top_user else 0,
            "top_text_channel_id": top_text_channel["channel_id"] if top_text_channel else None,
            "top_text_channel_messages": top_text_channel["message_count"] if top_text_channel else 0,
            "top_voice_channel_id": top_voice_channel["channel_id"] if top_voice_channel else None,
            "top_voice_channel_seconds": top_voice_channel["voice_seconds"] if top_voice_channel else 0,
        }

    async def get_music_stats(self, guild_id: int) -> dict[str, Any]:
        """Fetch comprehensive music playback statistics for a guild."""
        totals = await self.fetch_one(
            """
            SELECT
                COUNT(*) AS total_plays,
                COALESCE(SUM(actually_played_seconds), 0) AS total_listening_seconds
            FROM music_stats
            WHERE guild_id = ? AND status IN ('completed', 'skipped')
            """,
            (guild_id,),
        ) or {"total_plays": 0, "total_listening_seconds": 0}

        top_tracks = await self.fetch_all(
            """
            SELECT title, artist, COUNT(*) AS play_count
            FROM music_stats
            WHERE guild_id = ? AND status IN ('completed', 'skipped')
            GROUP BY LOWER(title), LOWER(artist)
            ORDER BY play_count DESC LIMIT 5
            """,
            (guild_id,),
        )

        top_requester = await self.fetch_one(
            """
            SELECT requester_id, COUNT(*) AS request_count
            FROM music_stats
            WHERE guild_id = ? AND requester_id IS NOT NULL AND status IN ('completed', 'skipped')
            GROUP BY requester_id
            ORDER BY request_count DESC LIMIT 1
            """,
            (guild_id,),
        )

        sources = await self.fetch_all(
            """
            SELECT source, COUNT(*) AS count
            FROM music_stats
            WHERE guild_id = ? AND status IN ('completed', 'skipped')
            GROUP BY source
            """,
            (guild_id,),
        )

        return {
            "total_plays": totals.get("total_plays", 0),
            "total_listening_seconds": totals.get("total_listening_seconds", 0),
            "top_tracks": top_tracks,
            "top_requester_id": top_requester["requester_id"] if top_requester else None,
            "top_requester_count": top_requester["request_count"] if top_requester else 0,
            "sources": {row["source"]: row["count"] for row in sources},
        }

    async def get_leaderboard(
        self,
        guild_id: int,
        category: str = "messages",
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """Fetch top users for a guild in messages, voice, or music."""
        col = "message_count"
        if category in ("voice", "hang"):
            col = "voice_seconds"
        elif category in ("music", "zene"):
            col = "tracks_requested"

        return await self.fetch_all(
            f"""
            SELECT user_id, {col} AS score
            FROM user_stats
            WHERE guild_id = ? AND {col} > 0
            ORDER BY {col} DESC LIMIT ?
            """,
            (guild_id, limit),
        )

    async def reset_user_stats(self, guild_id: int, user_id: int) -> None:
        """Reset all tracked statistics for a user in a guild."""
        if not self._conn:
            return
        await self._conn.execute(
            "DELETE FROM user_stats WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )
        await self._conn.execute(
            "DELETE FROM daily_user_stats WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )
        await self._conn.execute(
            "DELETE FROM voice_sessions WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )
        await self._conn.commit()

    async def reset_server_stats(self, guild_id: int) -> None:
        """Reset all tracked statistics for an entire guild."""
        if not self._conn:
            return
        tables = [
            "user_stats",
            "guild_stats",
            "channel_stats",
            "daily_user_stats",
            "daily_guild_stats",
            "music_stats",
            "voice_sessions",
        ]
        for tbl in tables:
            await self._conn.execute(f"DELETE FROM {tbl} WHERE guild_id = ?", (guild_id,))
        await self._conn.commit()

    async def cleanup_stale_voice_sessions(self, max_age_seconds: int = 86400) -> None:
        """Mark lingering is_active=1 sessions as closed to survive unclean bot restarts."""
        if not self._conn:
            return
        import time
        cutoff = int(time.time()) - max_age_seconds
        await self._conn.execute(
            "UPDATE voice_sessions SET is_active = 0, left_at = joined_at WHERE is_active = 1 AND joined_at < ?",
            (cutoff,),
        )
        await self._conn.commit()

    # =========================================================================
    # BUTTON ROLE PANELS REPOSITORY (bot/services/role_panels.py)
    # =========================================================================

    _PANEL_COLUMNS = ("channel_id", "name", "title", "description", "color", "thumbnail_url",
                      "image_url", "footer", "exclusive")

    async def create_role_panel(self, guild_id: int, created_by: int, panel: dict[str, Any],
                                buttons: list[dict[str, Any]]) -> int:
        """Insert a panel with its buttons; custom_id is derived from the generated row IDs."""
        if not self._conn:
            raise RuntimeError("Adatbázis nincs csatlakoztatva!")
        now = int(time.time())
        cols = ", ".join(self._PANEL_COLUMNS)
        marks = ", ".join("?" for _ in self._PANEL_COLUMNS)
        try:
            async with self._conn.execute(
                f"INSERT INTO role_panels (guild_id, {cols}, created_by, created_at, updated_at) "
                f"VALUES (?, {marks}, ?, ?, ?)",
                (guild_id, *(panel[c] for c in self._PANEL_COLUMNS), created_by, now, now),
            ) as cur:
                panel_id = int(cur.lastrowid or 0)
            await self._insert_panel_buttons(panel_id, buttons, start=0)
            await self._conn.commit()
        except Exception:
            await self._conn.rollback()
            raise
        return panel_id

    async def _insert_panel_buttons(self, panel_id: int, buttons: list[dict[str, Any]], start: int) -> None:
        assert self._conn is not None
        for pos, btn in enumerate(buttons, start):
            async with self._conn.execute(
                "INSERT INTO role_panel_buttons (panel_id, role_id, label, emoji, style, position) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (panel_id, btn["role_id"], btn["label"], btn.get("emoji"), btn["style"], pos),
            ) as cur:
                button_id = int(cur.lastrowid or 0)
            await self._conn.execute(
                "UPDATE role_panel_buttons SET custom_id = ? WHERE id = ?",
                (f"vantiq:rolepanel:{panel_id}:{button_id}", button_id),
            )

    async def get_role_panel(self, panel_id: int, guild_id: int | None = None) -> dict[str, Any] | None:
        """Panel row + ordered "buttons" list; guild_id (when given) must match."""
        row = await self.fetch_one("SELECT * FROM role_panels WHERE id = ?", (panel_id,))
        if row is None or (guild_id is not None and row["guild_id"] != guild_id):
            return None
        row["buttons"] = await self.fetch_all(
            "SELECT * FROM role_panel_buttons WHERE panel_id = ? ORDER BY position, id", (panel_id,)
        )
        return row

    async def list_role_panels(self, guild_id: int) -> list[dict[str, Any]]:
        panels = await self.fetch_all("SELECT * FROM role_panels WHERE guild_id = ? ORDER BY id", (guild_id,))
        if not panels:
            return []
        buttons = await self.fetch_all(
            "SELECT b.* FROM role_panel_buttons b JOIN role_panels p ON p.id = b.panel_id "
            "WHERE p.guild_id = ? ORDER BY b.position, b.id", (guild_id,)
        )
        by_panel: dict[int, list[dict[str, Any]]] = {}
        for b in buttons:
            by_panel.setdefault(b["panel_id"], []).append(b)
        for p in panels:
            p["buttons"] = by_panel.get(p["id"], [])
        return panels

    async def count_role_panels(self, guild_id: int) -> int:
        row = await self.fetch_one("SELECT COUNT(*) AS n FROM role_panels WHERE guild_id = ?", (guild_id,))
        return int(row["n"]) if row else 0

    async def get_role_panel_button(self, panel_id: int, button_id: int) -> dict[str, Any] | None:
        """Button joined with its panel; both IDs must belong together (never trust the client)."""
        return await self.fetch_one(
            "SELECT b.id AS button_id, b.role_id, b.label, b.emoji, b.style, b.custom_id, "
            "p.id AS panel_id, p.guild_id, p.channel_id, p.message_id, p.title, p.exclusive, p.status "
            "FROM role_panel_buttons b JOIN role_panels p ON p.id = b.panel_id "
            "WHERE b.id = ? AND b.panel_id = ?",
            (button_id, panel_id),
        )

    async def get_role_panel_role_ids(self, panel_id: int) -> list[int]:
        rows = await self.fetch_all("SELECT role_id FROM role_panel_buttons WHERE panel_id = ?", (panel_id,))
        return [r["role_id"] for r in rows]

    async def set_role_panel_message(self, panel_id: int, channel_id: int, message_id: int | None,
                                     status: str) -> None:
        await self.execute(
            "UPDATE role_panels SET channel_id = ?, message_id = ?, status = ?, updated_at = ? WHERE id = ?",
            (channel_id, message_id, status, int(time.time()), panel_id),
        )

    async def mark_role_panel_messages_missing(self, message_ids: Sequence[int]) -> list[dict[str, Any]]:
        """Called on message delete events; returns the affected panels."""
        ids = [int(m) for m in message_ids]
        if not ids:
            return []
        marks = ", ".join("?" for _ in ids)
        rows = await self.fetch_all(
            f"SELECT id, guild_id, message_id FROM role_panels WHERE message_id IN ({marks}) AND status = 'published'",
            ids,
        )
        if rows:
            await self.execute(
                f"UPDATE role_panels SET status = 'missing' WHERE message_id IN ({marks}) AND status = 'published'",
                ids,
            )
        return rows

    async def delete_role_panel(self, panel_id: int, guild_id: int) -> bool:
        if not self._conn:
            raise RuntimeError("Adatbázis nincs csatlakoztatva!")
        # buttons go with ON DELETE CASCADE (foreign_keys=ON); delete explicitly too for old connections
        await self._conn.execute(
            "DELETE FROM role_panel_buttons WHERE panel_id IN (SELECT id FROM role_panels WHERE id = ? AND guild_id = ?)",
            (panel_id, guild_id),
        )
        async with self._conn.execute(
            "DELETE FROM role_panels WHERE id = ? AND guild_id = ?", (panel_id, guild_id)
        ) as cur:
            deleted = cur.rowcount > 0
        await self._conn.commit()
        return deleted

    async def count_active_role_panels(self) -> int:
        row = await self.fetch_one("SELECT COUNT(*) AS n FROM role_panels WHERE status = 'published'")
        return int(row["n"]) if row else 0

    async def is_legacy_role_button(self, message_id: int, role_id: int) -> bool:
        """Old /rolepanel panels (custom_id role_toggle:<role_id>) are only valid for their own message."""
        row = await self.fetch_one(
            "SELECT 1 AS ok FROM reaction_roles WHERE message_id = ? AND role_id = ?", (message_id, role_id)
        )
        return row is not None

    # =========================================================================
    # STREAM ALERTS
    # =========================================================================

    STREAM_EDITABLE = ("channel_id", "role_id", "live_message", "video_message",
                       "notify_live", "notify_videos", "enabled")

    async def list_stream_alerts(self, guild_id: int | None = None) -> list[dict[str, Any]]:
        if guild_id is None:
            return await self.fetch_all("SELECT * FROM stream_alerts WHERE enabled = 1 ORDER BY id")
        return await self.fetch_all("SELECT * FROM stream_alerts WHERE guild_id = ? ORDER BY id", (guild_id,))

    async def get_stream_alert(self, guild_id: int, alert_id: int) -> dict[str, Any] | None:
        return await self.fetch_one("SELECT * FROM stream_alerts WHERE guild_id = ? AND id = ?", (guild_id, alert_id))

    async def count_stream_alerts(self, guild_id: int) -> int:
        row = await self.fetch_one("SELECT COUNT(*) AS n FROM stream_alerts WHERE guild_id = ?", (guild_id,))
        return int(row["n"]) if row else 0

    async def add_stream_alert(self, guild_id: int, platform: str, account: str, display_name: str,
                               values: dict[str, Any], created_by: int | None = None) -> int:
        """Insert a new alert. Raises ValueError when this account is already watched on the guild."""
        existing = await self.fetch_one(
            "SELECT id FROM stream_alerts WHERE guild_id = ? AND platform = ? AND account = ?",
            (guild_id, platform, account))
        if existing:
            raise ValueError(f"already exists:{existing['id']}")
        cols = {k: values[k] for k in self.STREAM_EDITABLE if k in values}
        names = ", ".join(["guild_id", "platform", "account", "display_name", "created_by", "created_at", *cols])
        marks = ", ".join("?" * (6 + len(cols)))
        return await self.execute(
            f"INSERT INTO stream_alerts ({names}) VALUES ({marks})",
            (guild_id, platform, account, display_name[:100], created_by, int(time.time()), *cols.values()))

    async def delete_stream_alert(self, guild_id: int, alert_id: int) -> bool:
        if not self._conn:
            raise RuntimeError("Adatbázis nincs csatlakoztatva!")
        async with self._conn.execute("DELETE FROM stream_alerts WHERE guild_id = ? AND id = ?",
                                      (guild_id, alert_id)) as cur:
            deleted = cur.rowcount > 0
        await self._conn.commit()
        return deleted

    async def get_stream_credentials(self, guild_id: int) -> dict[str, Any] | None:
        return await self.fetch_one("SELECT * FROM stream_credentials WHERE guild_id = ?", (guild_id,))

    async def set_stream_state(self, alert_id: int, **state: Any) -> None:
        """Internal bookkeeping written by the watcher loop (never from user input)."""
        allowed = {"live_id", "live_message_id", "live_channel_id", "seen_videos", "baseline_done",
                   "last_checked", "last_error", "last_post_at", "display_name"}
        cols = {k: v for k, v in state.items() if k in allowed}
        if cols:
            sets = ", ".join(f"{k} = ?" for k in cols)
            await self.execute(f"UPDATE stream_alerts SET {sets} WHERE id = ?", (*cols.values(), alert_id))

    # =========================================================================
    # STARBOARD
    # =========================================================================

    async def get_starboard_settings(self, guild_id: int) -> dict[str, Any]:
        row = await self.fetch_one("SELECT * FROM starboard_settings WHERE guild_id = ?", (guild_id,))
        if row:
            return row
        return {"guild_id": guild_id, "enabled": 0, "channel_id": None, "emoji": "⭐", "threshold": 3,
                "allow_self": 0, "ignored_channels": "[]"}

    async def update_starboard_settings(self, guild_id: int, **kwargs: Any) -> None:
        allowed = {"enabled", "channel_id", "emoji", "threshold", "allow_self", "ignored_channels"}
        cols = {k: v for k, v in kwargs.items() if k in allowed}
        if not cols:
            return
        await self.execute("INSERT OR IGNORE INTO starboard_settings (guild_id) VALUES (?)", (guild_id,))
        sets = ", ".join(f"{k} = ?" for k in cols)
        await self.execute(f"UPDATE starboard_settings SET {sets} WHERE guild_id = ?", (*cols.values(), guild_id))

    async def get_starboard_post(self, guild_id: int, message_id: int) -> dict[str, Any] | None:
        return await self.fetch_one("SELECT * FROM starboard_posts WHERE guild_id = ? AND message_id = ?",
                                    (guild_id, message_id))

    async def save_starboard_post(self, guild_id: int, message_id: int, channel_id: int, author_id: int | None,
                                  star_message_id: int | None, stars: int) -> None:
        await self.execute(
            "INSERT INTO starboard_posts (guild_id, message_id, channel_id, author_id, star_message_id, stars) "
            "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(guild_id, message_id) DO UPDATE SET "
            "star_message_id = excluded.star_message_id, stars = excluded.stars",
            (guild_id, message_id, channel_id, author_id, star_message_id, stars))

    async def delete_starboard_post(self, guild_id: int, message_id: int) -> None:
        await self.execute("DELETE FROM starboard_posts WHERE guild_id = ? AND message_id = ?", (guild_id, message_id))

    # =========================================================================
    # BIRTHDAYS
    # =========================================================================

    async def set_birthday(self, guild_id: int, user_id: int, month: int, day: int) -> None:
        await self.execute(
            "INSERT INTO birthdays (guild_id, user_id, month, day) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(guild_id, user_id) DO UPDATE SET month = excluded.month, day = excluded.day",
            (guild_id, user_id, month, day))

    async def get_birthday(self, guild_id: int, user_id: int) -> dict[str, Any] | None:
        return await self.fetch_one("SELECT * FROM birthdays WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))

    async def delete_birthday(self, guild_id: int, user_id: int) -> bool:
        existed = await self.get_birthday(guild_id, user_id) is not None
        await self.execute("DELETE FROM birthdays WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
        return existed

    async def list_birthdays(self, guild_id: int) -> list[dict[str, Any]]:
        return await self.fetch_all("SELECT * FROM birthdays WHERE guild_id = ? ORDER BY month, day", (guild_id,))

    async def birthdays_on(self, guild_id: int, dates: list[tuple[int, int]]) -> list[dict[str, Any]]:
        if not dates:
            return []
        where = " OR ".join("(month = ? AND day = ?)" for _ in dates)
        params: list[int] = [guild_id]
        for month, day in dates:
            params += [month, day]
        return await self.fetch_all(f"SELECT * FROM birthdays WHERE guild_id = ? AND ({where})", params)

    async def get_birthday_settings(self, guild_id: int) -> dict[str, Any]:
        row = await self.fetch_one("SELECT * FROM birthday_settings WHERE guild_id = ?", (guild_id,))
        return row or {"guild_id": guild_id, "enabled": 0, "channel_id": None, "role_id": None,
                       "message": None, "last_run": None}

    async def list_birthday_settings(self) -> list[dict[str, Any]]:
        return await self.fetch_all("SELECT * FROM birthday_settings WHERE enabled = 1")

    async def update_birthday_settings(self, guild_id: int, **kwargs: Any) -> None:
        allowed = {"enabled", "channel_id", "role_id", "message", "last_run"}
        cols = {k: v for k, v in kwargs.items() if k in allowed}
        if not cols:
            return
        await self.execute("INSERT OR IGNORE INTO birthday_settings (guild_id) VALUES (?)", (guild_id,))
        sets = ", ".join(f"{k} = ?" for k in cols)
        await self.execute(f"UPDATE birthday_settings SET {sets} WHERE guild_id = ?", (*cols.values(), guild_id))

    # =========================================================================
    # SERVER LOG ROUTING
    # =========================================================================

    async def get_log_config(self, guild_id: int) -> str | None:
        row = await self.fetch_one("SELECT data FROM log_settings WHERE guild_id = ?", (guild_id,))
        return row["data"] if row else None

    async def set_log_config(self, guild_id: int, data: str) -> None:
        await self.execute(
            "INSERT INTO log_settings (guild_id, data) VALUES (?, ?) "
            "ON CONFLICT(guild_id) DO UPDATE SET data = excluded.data", (guild_id, data))

    # =========================================================================
    # CHANNEL GAMES (counting, word chain)
    # =========================================================================

    COUNTING_DEFAULTS: dict[str, Any] = {"enabled": 0, "channel_id": None, "current": 0, "high_score": 0,
                                         "last_user_id": None, "last_message_id": None, "no_double": 1,
                                         "reset_on_fail": 1, "numbers_only": 1, "total": 0, "fails": 0}
    WORDCHAIN_DEFAULTS: dict[str, Any] = {"enabled": 0, "channel_id": None, "last_word": None, "last_user_id": None,
                                          "last_message_id": None, "chain_length": 0, "record": 0, "no_double": 1,
                                          "no_repeat": 1, "reset_on_fail": 0, "merge_accents": 1, "allow_names": 1,
                                          "custom_words": "[]"}

    async def _get_game(self, table: str, defaults: dict[str, Any], guild_id: int) -> dict[str, Any]:
        row = await self.fetch_one(f"SELECT * FROM {table} WHERE guild_id = ?", (guild_id,))
        return row or {"guild_id": guild_id, **defaults}

    async def _update_game(self, table: str, defaults: dict[str, Any], guild_id: int, values: dict[str, Any]) -> None:
        cols = {k: v for k, v in values.items() if k in defaults}
        if not cols:
            return
        await self.execute(f"INSERT OR IGNORE INTO {table} (guild_id) VALUES (?)", (guild_id,))
        sets = ", ".join(f"{k} = ?" for k in cols)
        await self.execute(f"UPDATE {table} SET {sets} WHERE guild_id = ?", (*cols.values(), guild_id))

    async def get_counting_settings(self, guild_id: int) -> dict[str, Any]:
        return await self._get_game("counting_settings", self.COUNTING_DEFAULTS, guild_id)

    async def update_counting_settings(self, guild_id: int, **values: Any) -> None:
        await self._update_game("counting_settings", self.COUNTING_DEFAULTS, guild_id, values)

    async def get_wordchain_settings(self, guild_id: int) -> dict[str, Any]:
        return await self._get_game("wordchain_settings", self.WORDCHAIN_DEFAULTS, guild_id)

    async def update_wordchain_settings(self, guild_id: int, **values: Any) -> None:
        await self._update_game("wordchain_settings", self.WORDCHAIN_DEFAULTS, guild_id, values)

    async def wordchain_word_used(self, guild_id: int, word: str) -> bool:
        return await self.fetch_one("SELECT 1 FROM wordchain_used WHERE guild_id = ? AND word = ?",
                                    (guild_id, word)) is not None

    async def wordchain_add_used(self, guild_id: int, word: str) -> None:
        await self.execute("INSERT OR IGNORE INTO wordchain_used (guild_id, word) VALUES (?, ?)", (guild_id, word))

    async def wordchain_clear_used(self, guild_id: int) -> None:
        await self.execute("DELETE FROM wordchain_used WHERE guild_id = ?", (guild_id,))

    # =========================================================================
    # HONEYPOT CHANNEL
    # =========================================================================

    HONEYPOT_DEFAULTS: dict[str, Any] = {"enabled": 0, "channel_id": None, "action": "softban", "delete_hours": 1,
                                         "ignored_roles": "[]", "notify_user": 1, "post_warning": 1,
                                         "warning_channel_id": None, "warning_message_id": None, "caught": 0}

    async def get_honeypot_settings(self, guild_id: int) -> dict[str, Any]:
        row = await self.fetch_one("SELECT * FROM honeypot_settings WHERE guild_id = ?", (guild_id,))
        return row or {"guild_id": guild_id, **self.HONEYPOT_DEFAULTS}

    async def update_honeypot_settings(self, guild_id: int, **kwargs: Any) -> None:
        allowed = set(self.HONEYPOT_DEFAULTS)
        cols = {k: v for k, v in kwargs.items() if k in allowed}
        if not cols:
            return
        await self.execute("INSERT OR IGNORE INTO honeypot_settings (guild_id) VALUES (?)", (guild_id,))
        sets = ", ".join(f"{k} = ?" for k in cols)
        await self.execute(f"UPDATE honeypot_settings SET {sets} WHERE guild_id = ?", (*cols.values(), guild_id))

    async def bump_honeypot_caught(self, guild_id: int) -> None:
        await self.execute("UPDATE honeypot_settings SET caught = caught + 1 WHERE guild_id = ?", (guild_id,))

    # =========================================================================
    # STATISTICS CHANNELS
    # =========================================================================

    async def list_stat_channels(self, guild_id: int | None = None) -> list[dict[str, Any]]:
        if guild_id is None:
            return await self.fetch_all("SELECT * FROM stat_channels ORDER BY guild_id, id")
        return await self.fetch_all("SELECT * FROM stat_channels WHERE guild_id = ? ORDER BY id", (guild_id,))

    async def get_stat_channel(self, guild_id: int, counter_id: int) -> dict[str, Any] | None:
        return await self.fetch_one("SELECT * FROM stat_channels WHERE guild_id = ? AND id = ?", (guild_id, counter_id))

    async def add_stat_channel(self, guild_id: int, channel_id: int, template: str) -> int:
        return await self.execute(
            "INSERT INTO stat_channels (guild_id, channel_id, template, created_at) VALUES (?, ?, ?, ?)",
            (guild_id, channel_id, template, int(time.time())))

    async def update_stat_channel(self, guild_id: int, counter_id: int, **values: Any) -> None:
        allowed = {"template", "last_name", "last_update", "last_error"}
        cols = {k: v for k, v in values.items() if k in allowed}
        if cols:
            sets = ", ".join(f"{k} = ?" for k in cols)
            await self.execute(f"UPDATE stat_channels SET {sets} WHERE guild_id = ? AND id = ?",
                               (*cols.values(), guild_id, counter_id))

    async def delete_stat_channel(self, guild_id: int, counter_id: int) -> bool:
        existed = await self.get_stat_channel(guild_id, counter_id) is not None
        await self.execute("DELETE FROM stat_channels WHERE guild_id = ? AND id = ?", (guild_id, counter_id))
        return existed
