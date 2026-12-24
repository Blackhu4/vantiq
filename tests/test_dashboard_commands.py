"""Dynamic command catalogue, owner privacy, guild controls, default localization."""
from __future__ import annotations
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, AsyncMock

from discord import app_commands
from bot.core.command_catalog import catalog, command_allowed, setting_ids, disabled_commands
from bot.core.checks import is_owner
from bot.core import log_texts
from bot.core.bot import GuildCommandTree

async def fake_callback(interaction):
    return None

class CommandCatalogTests(unittest.TestCase):
    def test_new_commands_appear_and_developer_commands_do_not(self):
        cmds = [
            app_commands.Command(name='newfeature', description='Feature created yesterday', callback=fake_callback),
            app_commands.Command(name='premium-add', description='Developer only', callback=fake_callback),
            app_commands.Group(name='owner', description='Owner diagnostics'),
            app_commands.Command(name='ping', description='Késleltetés', callback=fake_callback),
        ]
        fake_tree = SimpleNamespace(get_commands=lambda: cmds)
        found = catalog(fake_tree)
        self.assertIn('newfeature', [c['name'] for c in found])
        self.assertNotIn('owner', [c['name'] for c in found])
        self.assertNotIn('premium-add', [c['name'] for c in found])
        self.assertIn('Check bot latency', next(c for c in found if c['name']=='ping')['description']['en'])
        self.assertIn('Feature created yesterday', next(c for c in found if c['name']=='newfeature')['description']['en'])

    def test_newly_added_owner_only_commands_are_automatically_private(self):
        @is_owner()
        @app_commands.command(name="futuredev", description="Owner controls")
        async def futuredev(interaction):
            pass
        fake_tree = SimpleNamespace(get_commands=lambda: [futuredev])
        self.assertEqual(catalog(fake_tree), [])

    def test_guild_rules_keep_emergency_controls_available(self):
        settings={'disabled_commands':'["ban", "welcome"]', 'command_channel_ids':'["123", "456"]'}
        self.assertFalse(command_allowed('ban', 123, settings))
        self.assertFalse(command_allowed('welcome set', 123, settings))
        self.assertFalse(command_allowed('play', 999, settings))
        self.assertTrue(command_allowed('play', 456, settings))
        self.assertTrue(command_allowed('setup', 999, settings))
        self.assertTrue(command_allowed('language', 999, settings))
        self.assertTrue(command_allowed('owner sync', 999, settings))

    def test_event_log_translations(self):
        self.assertEqual(log_texts.label('🗑️ Csatorna Törölve', 'en'), '🗑️ Channel deleted')
        self.assertEqual(log_texts.label('Felhasználó', 'en'), 'User')
        self.assertEqual(log_texts.lines('Csatorna ID: 123', 'en'), 'Channel ID: 123')
