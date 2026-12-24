"""
Application configuration module.
Loads environment variables and exposes typed settings for the Discord bot.
"""

from __future__ import annotations

import os
from pathlib import Path
from dotenv import load_dotenv

# Base directory paths
BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
LOGS_DIR = BASE_DIR / "logs"

# Ensure runtime directories exist
DATA_DIR.mkdir(parents=True, exist_ok=True)
LOGS_DIR.mkdir(parents=True, exist_ok=True)

# Load environment variables from .env file
load_dotenv(dotenv_path=BASE_DIR / ".env")


class Config:
    """Application runtime configuration."""

    # One token per platform; BOT_TOKEN (below) picks the one for BOT_PLATFORM.
    DISCORD_TOKEN: str = os.getenv("DISCORD_TOKEN", "").strip()
    DAWGCORD_TOKEN: str = os.getenv("DAWGCORD_TOKEN", "").strip()
    # OWNER_IDS accepts a comma- or semicolon-separated list. Keep OWNER_ID
    # as a backwards-compatible alias so existing deployments continue to work.
    _raw_owner_ids = os.getenv("OWNER_IDS", "").strip()
    _raw_owner_id = os.getenv("OWNER_ID", "").strip()
    _owner_id_values: list[int] = []
    for _raw_owner_value in (_raw_owner_ids, _raw_owner_id):
        for _owner_part in _raw_owner_value.replace(";", ",").split(","):
            _owner_part = _owner_part.strip()
            if _owner_part.isdigit():
                _parsed_owner_id = int(_owner_part)
                if _parsed_owner_id > 0 and _parsed_owner_id not in _owner_id_values:
                    _owner_id_values.append(_parsed_owner_id)
    OWNER_IDS: frozenset[int] = frozenset(_owner_id_values)
    # Legacy single-owner attribute; use is_owner() for permission checks.
    OWNER_ID: int = _owner_id_values[0] if _owner_id_values else 0

    @classmethod
    def is_owner(cls, user_id: int) -> bool:
        """Return whether a user ID belongs to any configured bot owner."""
        return user_id in getattr(cls, "OWNER_IDS", ()) or (
            bool(getattr(cls, "OWNER_ID", 0)) and user_id == cls.OWNER_ID
        )

    # DISBOARD Bump Tracker
    _raw_disboard_id = os.getenv("DISBOARD_BOT_ID", "302050872383242240").strip()
    DISBOARD_BOT_ID: int = int(_raw_disboard_id) if _raw_disboard_id.isdigit() else 302050872383242240
    DEFAULT_BUMP_GRACE_MINUTES: int = 15

    # Spotify Web API (Metadata resolution)
    SPOTIFY_CLIENT_ID: str = os.getenv("SPOTIFY_CLIENT_ID", "").strip()
    SPOTIFY_CLIENT_SECRET: str = os.getenv("SPOTIFY_CLIENT_SECRET", "").strip()

    # yt-dlp Optional Parameters
    YTDLP_COOKIE_FILE: str = os.getenv("YTDLP_COOKIE_FILE", "").strip()
    YTDLP_POT_PROVIDER_BASE_URL: str = os.getenv("YTDLP_POT_PROVIDER_BASE_URL", "").strip()

    # Pinterest pictures (/search): Google Images through serper.dev
    IMAGE_SEARCH_PROVIDER: str = os.getenv("IMAGE_SEARCH_PROVIDER", "serper").strip().lower()
    IMAGE_SEARCH_API_KEY: str = os.getenv("IMAGE_SEARCH_API_KEY", "").strip()

    # /lastfm, /minecraft hypixel, /fortnite, /github (all optional; a command without its key says so)
    LASTFM_API_KEY: str = os.getenv("LASTFM_API_KEY", "").strip()
    HYPIXEL_API_KEY: str = os.getenv("HYPIXEL_API_KEY", "").strip()
    FORTNITE_API_KEY: str = os.getenv("FORTNITE_API_KEY", "").strip()
    GITHUB_TOKEN: str = os.getenv("GITHUB_TOKEN", "").strip()
    # More servers for /minecraft randomserver, separated by commas
    MINECRAFT_SERVERS: list[str] = [s.strip().lower() for s in os.getenv("MINECRAFT_SERVERS", "").split(",") if s.strip()]

    # Platform: just type "discord" or "dawgcord" (or "meowcord") and the API base +
    # voice transport switch automatically. "custom" = any other Spacebar server (needs
    # DISCORD_API_BASE). Only BOT_PLATFORM belongs in .env; the rest are optional overrides.
    # platform -> (API base, CDN base, web client base). Dawgcord values come from
    # https://api.dawgcord.lol/api/v9/policies/instance/domains
    PLATFORM_PRESETS: dict[str, tuple[str, str, str]] = {
        "discord": ("", "https://cdn.discordapp.com", "https://discord.com"),
        "dawgcord": ("https://api.dawgcord.lol/api/v10", "https://dawgcord.lol", "https://dawgcord.lol"),
        "meowcord": ("https://api.dawgcord.lol/api/v10", "https://dawgcord.lol", "https://dawgcord.lol"),  # same instance
    }
    BOT_PLATFORM: str = os.getenv("BOT_PLATFORM", "discord").strip().lower()
    _on_spacebar = BOT_PLATFORM in ("dawgcord", "meowcord", "custom", "spacebar")
    # Slash commands per server, in the server's language. Off (or on a Discord-compatible server): one global list.
    GUILD_COMMANDS: bool = BOT_PLATFORM == "discord" and os.getenv("GUILD_COMMANDS", "true").strip().lower() in ("1", "true", "yes", "on")
    BOT_TOKEN: str = DAWGCORD_TOKEN if _on_spacebar else DISCORD_TOKEN

    # Explicit DISCORD_API_BASE overrides the preset; ignored on platform=discord.
    DISCORD_API_BASE: str = (
        "" if BOT_PLATFORM == "discord"
        else os.getenv("DISCORD_API_BASE", "").strip() or PLATFORM_PRESETS.get(BOT_PLATFORM, ("",))[0]
    )
    # Where avatars/icons live and where the web client (OAuth2 authorize page) is.
    DISCORD_CDN_BASE: str = (
        os.getenv("DISCORD_CDN_BASE", "").strip().rstrip("/")
        or PLATFORM_PRESETS.get(BOT_PLATFORM, PLATFORM_PRESETS["discord"])[1]
    )
    DISCORD_WEB_BASE: str = (
        os.getenv("DISCORD_WEB_BASE", "").strip().rstrip("/")
        or PLATFORM_PRESETS.get(BOT_PLATFORM, PLATFORM_PRESETS["discord"])[2]
    )

    # Voice transport: "auto" (WebRTC on custom instances, UDP on discord.com), "webrtc" or "udp"
    VOICE_PROTOCOL: str = os.getenv("VOICE_PROTOCOL", "auto").strip().lower()

    # A button in /help, /about and /setup
    SUPPORT_URL: str = os.getenv("SUPPORT_URL", "").strip()
    # The name in /about
    AUTHOR: str = os.getenv("AUTHOR", "").strip() or "Blackhu"

    # Modules that should not be loaded, by file name in bot/cogs (for example: casino,music)
    DISABLED_MODULES: frozenset[str] = frozenset(m.strip().lower() for m in os.getenv("DISABLED_MODULES", "").split(",") if m.strip())

    # Sharding: empty = Discord decides (recommended). A number forces that many shards.
    _raw_shards = os.getenv("SHARD_COUNT", "").strip()
    SHARD_COUNT: int | None = int(_raw_shards) if _raw_shards.isdigit() and int(_raw_shards) > 0 else None

    # Stream alerts (/social)
    TWITCH_CLIENT_ID: str = os.getenv("TWITCH_CLIENT_ID", "").strip()
    TWITCH_CLIENT_SECRET: str = os.getenv("TWITCH_CLIENT_SECRET", "").strip()
    YOUTUBE_API_KEY: str = os.getenv("YOUTUBE_API_KEY", "").strip()      # optional: live/upcoming detection
    TIKTOK_RSS_URL: str = os.getenv("TIKTOK_RSS_URL", "").strip()        # optional: new TikTok videos via RSS bridge
    _raw_stream_minutes = os.getenv("STREAM_CHECK_MINUTES", "2").strip()
    STREAM_CHECK_MINUTES: int = max(1, int(_raw_stream_minutes)) if _raw_stream_minutes.isdigit() else 2

    # Birthdays: which time zone "today" is in, and the hour the greeting is posted
    BIRTHDAY_TIMEZONE: str = os.getenv("BIRTHDAY_TIMEZONE", "Europe/Budapest").strip() or "Europe/Budapest"
    _raw_bday_hour = os.getenv("BIRTHDAY_HOUR", "8").strip()
    BIRTHDAY_HOUR: int = min(23, int(_raw_bday_hour)) if _raw_bday_hour.isdigit() else 8

    # Limits for every server. Raise them as you like.
    MAX_STAT_CHANNELS: int = 5
    MAX_CUSTOM_COMMANDS: int = 10           # Discord allows 100 commands per server, the bot's own ones included
    MAX_STREAM_ALERTS: int = 10
    MAX_LEVEL_REWARDS: int = 10
    MAX_BLOCKED_WORDS: int = 100
    MAX_BACKUPS: int = 5
    MAX_OPEN_TICKETS: int = 2               # per member

    # Database
    DATABASE_PATH: Path = BASE_DIR / os.getenv("DATABASE_PATH", "data/bot.db")
    # Empty = the SQLite file above. mongodb://, mongodb+srv://, redis:// or rediss:// = the data lives there.
    DATABASE_URL: str = os.getenv("DATABASE_URL", "").strip()
    DATABASE_NAME: str = os.getenv("DATABASE_NAME", "vantiq").strip() or "vantiq"

    # Logging
    LOG_LEVEL: str = os.getenv("LOG_LEVEL", "INFO").upper()
    LOG_FILE: Path = LOGS_DIR / "bot.log"

    # Bot Metadata
    BOT_VERSION: str = "1.0.0"
    # Where the source code is. /about links to it; the AGPL asks for the source of YOUR version, so change it if you change the code
    REPOSITORY: str = "https://github.com/Blackhu4/vantiq"

    # Color Palette for standard embeds
    COLOR_PRIMARY: int = 0x5865F2   # Discord Blurple
    COLOR_SUCCESS: int = 0x2ECC71   # Green
    COLOR_ERROR: int = 0xE74C3C     # Red
    COLOR_WARNING: int = 0xF1C40F   # Yellow
    COLOR_INFO: int = 0x3498DB      # Blue

    @classmethod
    def is_custom_instance(cls) -> bool:
        """True when the bot talks to a Discord-compatible server other than discord.com."""
        if cls.BOT_PLATFORM == "discord":
            return False
        if cls.BOT_PLATFORM in ("custom", "meowcord", "dawgcord", "spacebar"):
            return True
        return bool(cls.DISCORD_API_BASE) and "discord.com" not in cls.DISCORD_API_BASE.lower()

    @classmethod
    def use_webrtc_voice(cls) -> bool:
        """Spacebar based servers only accept WebRTC voice; discord.com uses UDP."""
        if cls.VOICE_PROTOCOL == "webrtc":
            return True
        if cls.VOICE_PROTOCOL == "udp":
            return False
        return cls.is_custom_instance()

    @classmethod
    def validate(cls) -> None:
        """Validate critical configuration fields."""
        if cls.BOT_PLATFORM not in ("discord", "custom", "meowcord", "dawgcord", "spacebar"):
            raise ValueError(f"Unknown BOT_PLATFORM: {cls.BOT_PLATFORM!r} (discord / dawgcord / meowcord / custom)")
        if cls.is_custom_instance() and not cls.DISCORD_API_BASE:
            raise ValueError("BOT_PLATFORM=custom needs DISCORD_API_BASE.")
        if not cls.BOT_TOKEN:
            raise ValueError(
                f"{'DAWGCORD_TOKEN' if cls.is_custom_instance() else 'DISCORD_TOKEN'} is missing. Copy .env.example to .env and fill it in."
            )
