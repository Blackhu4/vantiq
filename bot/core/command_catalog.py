"""Dynamic public slash command directory & guild-scoped command rules.

Commands are discovered from CommandTree each request: no manually maintained command list.
Developer-only commands are NEVER included in public JSON.
"""
from __future__ import annotations
import json
from discord import app_commands
from bot.core.everywhere import works
from bot.core.command_layout import permissions_of

# Developer commands remain private regardless of their registration order.
DEVELOPER_NAMES = {'owner', 'sync', 'reload', 'botstatus'}
# Management commands always remain available to avoid a server administrator lockout.
ESSENTIAL_NAMES = {'language', 'setup', 'settings', 'help'}

# How commands are grouped in /help, in this order.
# (icon, names en / hu / de / ja, commands). The icon is a name of static/icons.js and of bot/resources/icons; the Hungarian name is the website's translation key.
CATEGORIES = (
    ('settings', ('Setup', 'Alapbeállítás', 'Einrichtung', '設定'), ('setup', 'settings', 'language', 'embed', 'command', 'permissions')),
    ('gavel', ('Moderation', 'Moderáció', 'Moderation', 'モデレーション'), ('ban', 'unban', 'kick', 'timeout', 'untimeout', 'mute', 'unmute', 'warn', 'case', 'purge', 'mod', 'channel')),
    ('shield2', ('Protection and logs', 'Védelem és napló', 'Schutz und Protokoll', '保護とログ'), ('automod', 'antiraid', 'honeypot', 'verify', 'logs', 'invites')),
    ('archive', ('Backups', 'Mentések', 'Backups', 'バックアップ'), ('backup',)),
    ('tag2', ('Welcome and roles', 'Üdvözlés és rangok', 'Begrüßung und Rollen', 'ウェルカムとロール'), ('welcome', 'autorole', 'role', 'rolepanel')),
    ('ticket', ('Support', 'Ügyfélszolgálat', 'Support', 'サポート'), ('ticket', 'suggest')),
    ('bell', ('Alerts', 'Értesítők', 'Benachrichtigungen', '通知'), ('alerts', 'bump')),
    ('party', ('Community and events', 'Közösség és események', 'Community und Events', 'コミュニティとイベント'), ('giveaway', 'question', 'poll', 'birthday', 'nameday', 'starboard')),
    ('trophy', ('Levels and statistics', 'Szintek és statisztika', 'Level und Statistik', 'レベルと統計'), ('rank', 'leaderboard', 'xp', 'stats')),
    ('coins', ('Economy', 'Gazdaság', 'Wirtschaft', '経済'), ('eco',)),
    ('dices', ('Games', 'Játékok', 'Spiele', 'ゲーム'), ('game', 'channelgame')),
    ('smile', ('Fun', 'Szórakozás', 'Spaß', 'お楽しみ'), ('fun',)),
    ('heart', ('Roleplay', 'Roleplay', 'Roleplay', 'ロールプレイ'), ('roleplay',)),
    ('music2', ('Music', 'Zene', 'Musik', '音楽'), ('play', 'pause', 'resume', 'skip', 'stop', 'queue', 'nowplaying', 'music', 'lastfm')),
    ('image2', ('Media', 'Média', 'Medien', 'メディア'), ('audio', 'media', 'gif', 'search')),
    ('mic2', ('Voicemaster', 'Voicemaster', 'Voicemaster', 'Voicemaster'), ('voice',)),
    ('game', ('Gaming', 'Gaming', 'Gaming', 'ゲーミング'), ('minecraft', 'steam', 'fortnite')),
    ('build', ('Utilities', 'Segédeszközök', 'Werkzeuge', 'ユーティリティ'), ('define', 'tts', 'text', 'download', 'website', 'github', 'currency', 'remind')),
    ('info', ('Info', 'Infó', 'Info', '情報'), ('help', 'about', 'ping', 'userinfo', 'serverinfo', 'avatar', 'invite', 'mydata', 'deletedata')),
)
# 1.1.0: old name -> new name. The database moves switched-off commands over once.
RENAMED = {
           'warnings': 'warn list',
           'warn': 'warn add',
           'delwarn': 'warn remove',
           'clearwarnings': 'warn clear',
           'case': 'case view',
           'modhistory': 'case history',
           'fakepermissions add': 'permissions add',
           'fakepermissions remove': 'permissions remove',
           'fakepermissions list': 'permissions list',
           'fakepermissions': 'permissions',
           'money add': 'economy addmoney',
           'shopadmin add': 'economy additem',
           'get pfp': 'search pfp',
           'get banner': 'search banner',
           'clearqueue': 'queue clear',
           'remove': 'queue remove',
           'shuffle': 'queue shuffle',
           'queue': 'queue show',
           'disconnect': 'leave',
           'slots': 'eco games reels',
           'blackjack': 'eco games twentyone',
           'roulette': 'eco games wheel',
           'crash': 'eco games rocket',
           'ticketpanel': 'ticket panel',
           'autorole set': 'autorole add',
           'autorole show': 'autorole list'}
_OTHER = next(i for i, c in enumerate(CATEGORIES) if c[1][0] == 'Utilities')   # a command that is in no list
_GROUP_OF = {name: i for i, (_emoji, _names, commands) in enumerate(CATEGORIES) for name in commands}


def category_index(name: str) -> int:
    return _GROUP_OF.get(name.split()[0], _OTHER)


# Metadata may provide localized descriptions. Unrecognized/new commands are still
# discovered automatically; when no translation is supplied, its source description is used.
DESCRIPTIONS = {
  'ping': ('Check bot latency.', 'Bot késleltetésének ellenőrzése.'),
  'help': ('View available slash commands.', 'Elérhető slash parancsok listája.'),
  'language': ('Set the server language.', 'Szerver nyelvének beállítása.'),
  'setup': ('Open the server setup menu.', 'Szerver beállítási menüje.'),
  'ban': ('Ban a server member.', 'Tag kitiltása a szerverről.'),
  'kick': ('Remove a member from the server.', 'Tag eltávolítása a szerverről.'),
  'unban': ('Remove a user ban.', 'Kitiltás visszavonása.'),
  'timeout': ('Temporarily mute a member.', 'Tag ideiglenes némítása.'),
  'purge': ('Delete channel messages.', 'Csatornaüzenetek törlése.'),
  'logs': ('Configure server audit logs.', 'Szerver naplózásának beállítása.'),
  'automod': ('Configure automatic moderation.', 'Automatikus moderáció beállítása.'),
  'welcome': ('Manage welcome messages.', 'Üdvözlő üzenetek kezelése.'),
  'ticket': ('Manage support tickets.', 'Támogatási jegyek kezelése.'),
  'play': ('Play music in voice.', 'Zene lejátszása a hangcsatornában.'),
  'pause': ('Pause playback.', 'Lejátszás szüneteltetése.'),
  'resume': ('Resume playback.', 'Lejátszás folytatása.'),
  'stop': ('Stop playback.', 'Lejátszás leállítása.'),
  'skip': ('Skip the current song.', 'Aktuális dal átugrása.'),
  'music volume': ('Adjust music volume.', 'Zene hangerejének módosítása.'),
  'rank': ('View your current rank.', 'Aktuális rangod megtekintése.'),
  'leaderboard': ('Show server rankings.', 'Szerver ranglistájának megtekintése.'),
  'serverinfo': ('View server information.', 'Szerverinformációk megtekintése.'),
  'userinfo': ('View user information.', 'Felhasználói információk megtekintése.'),
  'about': ('Get to know the bot: numbers, shards and credits.', 'Ismerd meg a botot: számok, shardok és köszönet.'),
  'invite': ('Get the bot invitation link.', 'Bot meghívólinkjének lekérése.'),
  'avatar': ('View a profile picture.', 'Profilkép megtekintése.'),
  'mute': ('Mute a member with the Muted role.', 'Tag némítása a Muted ranggal.'),
  'unmute': ('Remove a member\'s mute.', 'Tag némításának feloldása.'),
  'embed': ('Create a custom embed message.', 'Egyedi embed üzenet létrehozása.'),
  'autorole': ('Give new members a role automatically.', 'Automatikus rang az új tagoknak.'),
  'alerts': ('Live streams, new videos, free games and news.', 'Élő adások, új videók, ingyen játékok és hírek.'),
  'starboard': ('Highlight messages that collect enough star reactions.', 'Sok csillag reakciót kapott üzenetek kiemelése.'),
  'birthday': ('Save your birthday and get greeted on the day.', 'Születésnap mentése és köszöntés a nagy napon.'),
}


def public_command(command) -> bool:
    parts = getattr(command, 'qualified_name', command.name).split()
    if any(p in DEVELOPER_NAMES for p in parts):
        return False
    # Owner checks are tagged by bot.core.checks.is_owner(). This automatically
    # keeps newly added @is_owner commands private without catalog maintenance.
    checks = getattr(command, 'checks', ()) or ()
    if any(getattr(check, '__vantiq_developer_only__', False) for check in checks):
        return False
    # Hide whole command groups when all their descendants require owner access.
    if isinstance(command, app_commands.Group):
        children = list(command.walk_commands())
        if children and all(not public_command(child) for child in children if isinstance(child, app_commands.Command)):
            return False
    return True


def walk_public_commands(tree):
    for root in tree.get_commands():
        if not public_command(root) or not isinstance(root, (app_commands.Command, app_commands.Group)):
            continue
        yield root
        if isinstance(root, app_commands.Group):
            for sub in root.walk_commands():
                if public_command(sub) and isinstance(sub, (app_commands.Command, app_commands.Group)):
                    yield sub


def command_category(command) -> str:
    """The cog (module) a command belongs to - used to group commands."""
    cog = getattr(command, 'binding', None)
    if cog is None and isinstance(command, app_commands.Group):
        cog = next((getattr(c, 'binding', None) for c in command.walk_commands()
                    if getattr(c, 'binding', None) is not None), None)
    if cog is None and getattr(command, 'parent', None) is not None:
        return command_category(command.parent)
    name = getattr(cog, 'qualified_name', None)
    return name if isinstance(name, str) and name else 'Egyéb'


def catalog(tree, hidden=None):
    """``hidden`` = modules to leave out; by default those that the bot owner switched off."""
    if hidden is None:
        from bot.core.features import FeatureStates
        states = getattr(getattr(tree, 'client', None), 'features', None)
        hidden = states.hidden_cogs() if isinstance(states, FeatureStates) else ()
    commands = []
    for command in walk_public_commands(tree):
        if hidden and command_category(command) in hidden:
            continue
        name = command.qualified_name
        localized = DESCRIPTIONS.get(name)  # full name only: "birthday remove" is not "remove"
        try:
            from bot.core.command_descriptions import DESCRIPTIONS as extended
            rich = extended.get(name) or {}
        except ImportError:
            rich = {}
        raw = command.description or ''
        # The metadata itself may have no localized variants. Keep all new
        # commands visible, with readable English/Hungarian fallbacks.
        source_hu = any(c in raw for c in 'áéíóöőúüűÁÉÍÓÖŐÚÜŰ')
        default_en = f'Use the /{name} slash command.' if source_hu else (raw or f'Use /{name}.')
        default_hu = raw if source_hu else f'A /{name} slash parancs használata.'
        fallback_en = localized[0] if localized else default_en
        fallback_hu = localized[1] if localized else default_hu
        needs = permissions_of(command)
        commands.append({
            'name': name, 'description': {
                'en': rich.get('en') or fallback_en,
                'hu': rich.get('hu') or fallback_hu,
                'de': rich.get('de') or fallback_en,
                'ja': rich.get('ja') or fallback_en,
                'es': rich.get('es') or fallback_en,
                'fr': rich.get('fr') or fallback_en,
            },
            'configurable': name.split()[0] not in ESSENTIAL_NAMES,
            'group': isinstance(command, app_commands.Group), 'everywhere': works(name), 'restricted': bool(needs), 'needs': needs,
            'options': [{'name': p.display_name, 'required': p.required} for p in getattr(command, 'parameters', ())],
            'module': command_category(command),
            'category': CATEGORIES[category_index(name)][1][1], 'icon': CATEGORIES[category_index(name)][0], 'order': category_index(name),
        })
    return sorted(commands, key=lambda c: c['name'])


def setting_ids(settings):
    try:
        ids = json.loads(settings.get('command_channel_ids') or '[]')
        return [int(x) for x in ids if str(x).isdigit()]
    except (ValueError, TypeError):
        return []


def disabled_commands(settings):
    try:
        names = json.loads(settings.get('disabled_commands') or '[]')
        return set(str(x) for x in names if isinstance(x, str))
    except (ValueError, TypeError):
        return set()


def command_allowed(name, channel_id, settings):
    root = name.split()[0]
    if root in ESSENTIAL_NAMES or root in DEVELOPER_NAMES:
        return True
    disabled = disabled_commands(settings)
    if any(name == entry or name.startswith(entry+' ') for entry in disabled):
        return False
    allowed = setting_ids(settings)
    return not allowed or channel_id in allowed
