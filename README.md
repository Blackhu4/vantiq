<p align="center">
  <img src="docs/images/banner.png" alt="Vantiq: one open-source Discord bot for your whole server" width="100%">
</p>

<p align="center">
  <img src="https://img.shields.io/badge/python-3.12%2B-67e0ff?style=flat-square&labelColor=0b1416" alt="Python 3.12 or newer">
  <img src="https://img.shields.io/badge/discord.py-2.6%2B-67e0ff?style=flat-square&labelColor=0b1416" alt="discord.py 2.6 or newer">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-AGPL--3.0-67e0ff?style=flat-square&labelColor=0b1416" alt="License: AGPL-3.0"></a>
  <a href="https://vantiq.lol"><img src="https://img.shields.io/badge/hosted_bot-vantiq.lol-67e0ff?style=flat-square&labelColor=0b1416" alt="Hosted bot: vantiq.lol"></a>
</p>

Vantiq is a Discord bot that replaces a whole list of others: moderation, tickets, levels, economy, music, games, alerts and Minecraft tools in one Python program. You run it yourself, every feature is free, and everything is set up with slash commands.

Don't want to host it? The ready-made bot is at **[vantiq.lol](https://vantiq.lol)**.

**[Features](#features)** · **[Quick start](#quick-start)** · **[Commands](#commands)** · **[Configuration](#configuration)** · **[Troubleshooting](#troubleshooting)** · **[Development](#development)**

## Features

<p align="center">
  <img src="docs/images/features.svg" alt="Moderation and protection, support tickets, levels and economy, your own commands, alerts, music and audio, community, Minecraft, several languages" width="100%">
</p>

## Quick start

You need:

- [Python](https://www.python.org/downloads/) 3.12 or newer
- [FFmpeg](https://ffmpeg.org/download.html) for music and audio
- a Discord account

### 1. Create the bot on Discord

1. Open the [Discord Developer Portal](https://discord.com/developers/applications) and press **New Application**.
2. On the **Bot** page, press **Reset Token** and keep the token for step 2.
3. On the same page, turn on **Server Members Intent** and **Message Content Intent**.

### 2. Install and start it

```bash
git clone https://github.com/Blackhu4/vantiq.git
cd vantiq
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env             # Windows: copy .env.example .env
```

Open `.env`, fill in `DISCORD_TOKEN` and `OWNER_IDS`, and start the bot:

```bash
python main.py
```

### 3. Add it to your server

In the Developer Portal, open **OAuth2 > URL Generator**, choose `bot` and `applications.commands`, then **Administrator** (or only the permissions you want), and open the link. Later you can use `/invite`.

In **Server Settings > Roles**, drag the bot's role above every role it should give out.

### 4. Set it up

Type `/setup` in Discord. It shows every module and lets you turn it on and choose its channel. `/help` lists all commands.

<details>
<summary><b>Run it with Docker</b></summary>

```bash
cp .env.example .env             # fill it in first
mkdir -p data logs && sudo chown 1000:1000 data logs
docker compose up -d --build
docker compose logs -f
```

The database and the logs stay in `data/` and `logs/`.
</details>

<details>
<summary><b>Keep it running with PM2</b></summary>

```bash
pm2 start main.py --name vantiq --interpreter .venv/bin/python
pm2 save
```
</details>

<details>
<summary><b>Keep it running with systemd</b></summary>

Save this as `/etc/systemd/system/vantiq.service`, then run `sudo systemctl enable --now vantiq`.

```ini
[Unit]
Description=Vantiq Discord bot
After=network-online.target
Wants=network-online.target

[Service]
User=vantiq
WorkingDirectory=/opt/vantiq
ExecStart=/opt/vantiq/.venv/bin/python main.py
Restart=always

[Install]
WantedBy=multi-user.target
```
</details>

## Commands

`/help` shows every command with its options, in the language of your server.

| Topic | Commands |
|---|---|
| Setup | `/setup` `/settings` `/language` `/permissions` `/command` `/embed` |
| Moderation | `/ban` `/kick` `/timeout` `/mute` `/warn` `/case` `/purge` `/mod` `/channel` |
| Protection and logs | `/automod` `/antiraid` `/verify` `/honeypot` `/logs` `/invites` `/backup` |
| Members and roles | `/welcome` `/autorole` `/role` `/rolepanel` `/rank` `/xp` `/leaderboard` `/stats` |
| Community | `/ticket` `/suggest` `/giveaway` `/poll` `/question` `/birthday` `/nameday` `/starboard` `/voice` |
| Economy and games | `/eco` `/game` `/channelgame` `/fun` `/roleplay` |
| Music and audio | `/play` `/queue` `/music` `/audio` `/lastfm` `/tts` |
| Pictures | `/media` `/gif` `/search` |
| Alerts | `/social` `/gamenews` `/bump` |
| Tools | `/minecraft` `/steam` `/fortnite` `/github` `/currency` `/define` `/download` `/website` `/text` `/remind` |
| Privacy | `/mydata` `/deletedata` |
| Bot owner | `/owner sync` `/owner reload` `/owner botstatus` `/owner guilds` |

A few things that are easy to miss:

- `/settings` changes everything that `/setup` doesn't show, such as opening hours for tickets or the XP for a message. All of them are listed in [docs/settings.md](docs/settings.md).
- `/command create` adds slash commands of your own to a server.
- `/permissions add` lets a role use moderation commands without the real Discord permission.
- `/language` offers English, Hungarian, German and Japanese. Command descriptions also exist in Spanish and French.

## Configuration

Everything about the bot itself is in `.env`, and each line of [.env.example](.env.example) explains what it does. Only the token and your user ID are required. Without the other keys, just the feature named next to them is off.

**Leave modules out.** `DISABLED_MODULES` takes file names from `bot/cogs`:

```env
DISABLED_MODULES=casino,hunt,music,audio_effects
```

**Limits.** The numbers under *Limits for every server* in [config.py](config.py) decide how many custom commands, alerts, backups and so on a server can have. Raise them as you like. Discord allows 100 slash commands per server, the bot's own ones included.

**Database.** SQLite needs no setup. For MongoDB or Redis, set `DATABASE_URL`; existing data moves over at the first start.

**Update.** Run `git pull`, then `pip install -r requirements.txt`, and restart the bot.

**Backup.** Stop the bot and copy the `data` folder and `.env`.

> [!WARNING]
> Never publish `.env`, `data/` or `logs/`. If your token was ever visible to somebody, reset it in the Developer Portal.

## Troubleshooting

| Problem | What to check |
|---|---|
| The bot stops with `PrivilegedIntentsRequired` | Turn on both intents from step 1 in the Developer Portal |
| No commands in Discord | Reload Discord with Ctrl + R. The invite link needs the `applications.commands` scope. `/owner sync` registers the commands again |
| The bot can't give a role | Move the bot's role above that role |
| The bot doesn't write into a channel | Check its permissions there. `/logs status` and `/verify status` name the exact problem |
| Music doesn't start | Run `ffmpeg -version`. Then update the downloader: `pip install -U yt-dlp` |
| YouTube asks to confirm that you're not a bot | Common on rented servers. See part 5 of `.env.example` |
| Something else | Look into `logs/bot.log`, or set `LOG_LEVEL=DEBUG` |

## Development

| Folder | What is in it |
|---|---|
| `bot/cogs` | Commands and events, one file for each topic |
| `bot/services` | The logic behind them |
| `bot/views` | Buttons, menus and forms |
| `bot/core` | Database, languages, permissions, command names |
| `bot/image`, `bot/music` | Picture editing and the music player |
| `bot/resources` | Translations, word lists and icons |
| `tests` | Tests that need neither Discord nor the internet |

```bash
pip install pytest pytest-asyncio
python -m pytest
```

Good to know before you change something:

- **Texts.** Many replies are written in Hungarian in the code. `bot/core/reply_language.py` translates them on the way out with `bot/resources/replies.json`, so a new Hungarian text needs a row there. Newer files hold all four languages in one table.
- **Commands.** `bot/core/command_layout.py` puts commands into groups, and `bot/core/command_descriptions.py` holds their descriptions. The tests fail when a new command has none.
- **Settings.** One line in `bot/services/server_settings.py` adds a setting to `/settings`.

Bug reports and pull requests are welcome.

## License

Vantiq is free software under the [GNU AGPL-3.0](LICENSE). You may use, change and share it. If you run a changed version for other people, you have to offer them its source code; put its address into `REPOSITORY` in `config.py`, and `/about` links to it.

Fonts, icons and word lists of other people are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). Vantiq is not affiliated with Discord.
