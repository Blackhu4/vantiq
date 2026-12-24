"""English by default for messages sent by the bot; preserve explicit Hungarian and custom templates."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import unittest

from bot.cogs.welcome import (OLD_WELCOME, NEW_WELCOME, OLD_GOODBYE,
                              NEW_GOODBYE, localized_template)
from bot.cogs.premium import PremiumCog
from config import Config


class EnglishDefaults(unittest.IsolatedAsyncioTestCase):
    def test_existing_database_default_templates_are_localized_not_overwritten(self):
        self.assertEqual(localized_template(OLD_WELCOME, "en"), NEW_WELCOME)
        self.assertEqual(localized_template(OLD_GOODBYE, "en", goodbye=True), NEW_GOODBYE)
        self.assertEqual(localized_template(NEW_WELCOME, "hu"), OLD_WELCOME)
        self.assertEqual(localized_template(NEW_GOODBYE, "hu", goodbye=True), OLD_GOODBYE)
        custom = "Welcome to our community! {mention}"
        self.assertEqual(localized_template(custom, "en"), custom)
        self.assertEqual(localized_template(custom, "hu"), custom)

    async def test_new_guild_receives_english_onboarding_by_default(self):
        channel = MagicMock()
        channel.permissions_for.return_value = SimpleNamespace(send_messages=True, embed_links=True)
        channel.send = AsyncMock()
        guild = SimpleNamespace(id=123, name="Test Community", me=object(),
                                system_channel=channel, text_channels=[])
        bot = SimpleNamespace(db=SimpleNamespace(get_language=AsyncMock(return_value="en")), user=None)
        with patch.object(Config, "DASHBOARD_URL", "https://vantiq.realblackhu.hu"), \
             patch.object(Config, "SUPPORT_URL", ""):
            await PremiumCog.on_guild_join(SimpleNamespace(bot=bot), guild)
        bot.db.get_language.assert_awaited_once_with(123)
        channel.send.assert_awaited_once()
        embed = channel.send.await_args.kwargs["embed"]
        self.assertIn("Thanks for adding", embed.title)
        self.assertIn("First step", embed.description)
        self.assertNotIn("Köszi", embed.description)

    async def test_hungarian_remains_opt_in(self):
        channel = MagicMock()
        channel.permissions_for.return_value = SimpleNamespace(send_messages=True, embed_links=True)
        channel.send = AsyncMock()
        guild = SimpleNamespace(id=123, name="Teszt Szerver", me=object(),
                                system_channel=channel, text_channels=[])
        bot = SimpleNamespace(db=SimpleNamespace(get_language=AsyncMock(return_value="hu")), user=None)
        with patch.object(Config, "DASHBOARD_URL", "https://vantiq.realblackhu.hu"), \
             patch.object(Config, "SUPPORT_URL", ""):
            await PremiumCog.on_guild_join(SimpleNamespace(bot=bot), guild)
        self.assertIn("Köszi", channel.send.await_args.kwargs["embed"].title)
