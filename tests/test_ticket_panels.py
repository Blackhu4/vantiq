"""Regression tests for ticket panel schema, strict Meowcord components and locale."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord
from discord.webhook.async_ import handle_message_parameters

import main
from bot.core.database import Database
from bot.services.ticket_panels import default_panel, validate_panel, decode_categories, make_panel_embed, local_category
from bot.views.ticket_views import TicketLaunchView


class FakeChannel(discord.TextChannel):
    pass


class PanelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.path = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.path.name) / "tickets.db")
        await self.db.connect()

    async def asyncTearDown(self):
        await self.db.close()
        self.path.cleanup()

    def fake_guild(self):
        return SimpleNamespace(get_channel=lambda i: None, get_role=lambda i: None)

    async def test_ticket_views_are_restart_persistent(self):
        from bot.views.ticket_views import TicketControlView, TicketLaunchView
        for view in (TicketControlView(), TicketLaunchView()):
            self.assertIsNone(view.timeout)
            self.assertTrue(view.children)
            self.assertTrue(all(getattr(item, "custom_id", None) for item in view.children))

    async def test_durable_panel_with_more_than_four_categories(self):
        panel = default_panel()
        panel["categories"] += [{"id":"other2","label":"Fifth category","label_hu":"Ötödik","description":"","description_hu":""}]
        values = validate_panel(self.fake_guild(), panel)
        panel_id = await self.db.save_ticket_panel(123, values)
        stored = await self.db.ticket_panel(123, panel_id)
        self.assertEqual(len(decode_categories(stored)), 6)
        self.assertEqual(stored['title'], 'How can we help?')
        self.assertEqual(stored['title_hu'], '')  # legacy column remains, unused
        self.assertEqual(make_panel_embed(stored, 'hu').title, '🎫 How can we help?')
        self.assertEqual(make_panel_embed(stored, 'en').title, '🎫 How can we help?')
        # Old records with different titles must render the shared title for both languages.
        legacy = {**stored, 'title_hu': 'Régi magyar cím'}
        self.assertEqual(make_panel_embed(legacy, 'hu').title, '🎫 How can we help?')
        self.assertNotIn('title_hu', default_panel())
        # Ignore old title_hu posted by cached clients; it must not win in HU.
        posted = {**panel, 'title_hu': 'Stale Hungarian title'}
        self.assertEqual(validate_panel(self.fake_guild(), posted)['title_hu'], '')
        await self.db.set_ticket_panel_message(123, panel_id, 456, 789)
        self.assertEqual((await self.db.ticket_panel_by_message(123, 789))['id'], panel_id)
        self.assertIsNone(await self.db.ticket_panel_by_message(999, 789))
        await self.db.delete_ticket_panel(123,panel_id)
        self.assertIsNone(await self.db.ticket_panel(123,panel_id))

    async def test_category_fields_shared_across_server_languages(self):
        panel = default_panel()
        category = panel["categories"][0]
        self.assertEqual(set(category), {"id", "label", "description", "emoji"})
        self.assertEqual(local_category(category, "label", "en"), category["label"])
        self.assertEqual(local_category(category, "label", "hu"), category["label"])
        self.assertEqual(local_category(category, "description", "en"), category["description"])
        self.assertEqual(local_category(category, "description", "hu"), category["description"])
        for lang in ("en", "hu"):
            dropdown = TicketLaunchView([category], lang).children[0]
            self.assertEqual(dropdown.options[0].label, category["label"])
            self.assertEqual(dropdown.options[0].description, category["description"])

    async def test_legacy_bilingual_categories_are_not_exposed_or_rendered(self):
        panel = default_panel()
        category = panel["categories"][0]
        category.update(label_hu="Régi magyar címke", description_hu="Régi magyar leírás")
        validated = validate_panel(self.fake_guild(), panel)
        self.assertNotIn("label_hu", validated["categories"])
        self.assertNotIn("description_hu", validated["categories"])
        self.assertEqual(local_category(category, "label", "hu"), category["label"])
        panel_id = await self.db.save_ticket_panel(123, validated)
        stored = await self.db.ticket_panel(123, panel_id)
        self.assertEqual(decode_categories(stored)[0]["label"], category["label"])
        # A saved v4 panel may still contain old per-language properties in JSON.
        legacy = {**stored, "categories": json.dumps([category])}
        decoded = decode_categories(legacy)[0]
        self.assertNotIn("label_hu", decoded)
        self.assertNotIn("description_hu", decoded)
        self.assertEqual(TicketLaunchView([decoded], "hu").children[0].options[0].label, category["label"])

    async def test_validation_limits_and_safe_ids(self):
        panel=default_panel()
        panel['categories'] += [dict(panel['categories'][0])]
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            validate_panel(self.fake_guild(), panel)
        panel['categories']= [{"id":"bad:id","label":"Invalid"}]
        with self.assertRaisesRegex(ValueError, 'Category ID'):
            validate_panel(self.fake_guild(),panel)
        panel['categories']=[{"id":str(i),"label":"OK"} for i in range(26)]
        with self.assertRaisesRegex(ValueError,'25'):
            validate_panel(self.fake_guild(),panel)

    async def test_meowcord_component_strips_modal_only_required(self):
        view = TicketLaunchView(default_panel()["categories"], 'hu')
        self.assertEqual(len(view.children[0].options), 5)
        self.assertEqual(view.children[0].placeholder, 'Válassz ticket kategóriát')
        with handle_message_parameters(view=view) as params:
            data = params.payload
        self.assertIn('required',data['components'][0]['components'][0])
        clean=main._strip_embed_flags(data)
        self.assertNotIn('required',clean['components'][0]['components'][0])
        self.assertEqual(clean['components'][0]['components'][0]['custom_id'], 'ticket:select_category')
        self.assertIn('required',data['components'][0]['components'][0])  # no mutating original
        with patch('config.Config.is_custom_instance', return_value=True):
            route = discord.http.Route('POST','/channels/{channel_id}/messages', channel_id=123)
            request = main._sanitize_rest_message_kwargs(route, {'json':data})
            self.assertNotIn('required',request['json']['components'][0]['components'][0])
            request_form = main._sanitize_rest_message_kwargs(route, {'form':[{'name':'payload_json','value':json.dumps(data)}]})
            payload=json.loads(request_form['form'][0]['value'])
            self.assertNotIn('required',payload['components'][0]['components'][0])



if __name__ == '__main__': unittest.main()
