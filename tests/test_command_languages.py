"""Regression for guild reply strings and client-locale slash description translations."""
import unittest
from types import SimpleNamespace
from discord import Locale, app_commands
from bot.core.i18n import t, CommandTranslator

class TestCommandLanguages(unittest.IsolatedAsyncioTestCase):
    def test_language_formatting(self):
        self.assertIn("Magyar", t("hu", "lang_set", language_name="Magyar"))
        self.assertIn("English", t("en", "lang_set", language_name="English"))

    async def test_client_description_localization(self):
        data = SimpleNamespace(name="dashboard", qualified_name="dashboard")
        ctx = app_commands.TranslationContext(app_commands.TranslationContextLocation.command_description, data)
        translator = CommandTranslator()
        self.assertIn("web dashboard", await translator.translate(app_commands.locale_str("dashboard"), Locale.american_english, ctx))
        self.assertIn("szerver", await translator.translate(app_commands.locale_str("dashboard"), Locale.hungarian, ctx))
