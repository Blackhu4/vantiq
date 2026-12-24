"""Tests for the Epic Games feed parser, the /embed colour parser, mutes DB and the DAVE voice signalling."""

from __future__ import annotations

import asyncio
import datetime
import struct
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import davey

from bot.cogs.embed_builder import parse_color
from bot.core.database import Database
from bot.music import webrtc_voice
from bot.services.epic_games import parse_free_games

NOW = datetime.datetime(2026, 10, 27, 20, 0, tzinfo=datetime.timezone.utc)


def element(title, *, live=None, upcoming=None, slug="home-horror", price=499):
    def group(windows):
        return [{"promotionalOffers": [
            {"startDate": s, "endDate": e, "discountSetting": {"discountType": "PERCENTAGE", "discountPercentage": pct}}
            for s, e, pct in windows]}] if windows else []
    return {
        "title": title,
        "id": f"id-{title}",
        "description": f"{title} description",
        "offerType": "BASE_GAME",
        "productSlug": None,
        "urlSlug": "a9152a8924cc4e438f0e61106ec02f7d",
        "catalogNs": {"mappings": [{"pageSlug": slug, "pageType": "productHome"}]},
        "keyImages": [{"type": "Thumbnail", "url": "https://img/thumb.png"},
                      {"type": "OfferImageWide", "url": "https://img/wide.png"}],
        "price": {"totalPrice": {"originalPrice": price, "fmtPrice": {"originalPrice": "$4.99"}}},
        "promotions": {"promotionalOffers": group(live), "upcomingPromotionalOffers": group(upcoming)},
    }


class EpicParserTests(unittest.TestCase):
    def payload(self, *elements):
        return {"data": {"Catalog": {"searchStore": {"elements": list(elements)}}}}

    def test_live_and_upcoming_free_games(self):
        payload = self.payload(
            element("Home", live=[("2026-10-22T15:00:00.000Z", "2026-10-29T15:00:00.000Z", 0)]),
            element("Discounted", live=[("2026-10-19T15:00:00.000Z", "2026-11-02T16:00:00.000Z", 20)]),
            element("Next", upcoming=[("2026-10-29T15:00:00.000Z", "2026-11-05T16:00:00.000Z", 0)], slug="next-game"),
            {"title": "No promo", "promotions": None},
        )
        games = parse_free_games(payload, NOW)
        self.assertEqual([(g.title, g.upcoming) for g in games], [("Home", False), ("Next", True)])
        home = games[0]
        self.assertEqual(home.url, "https://store.epicgames.com/en-US/p/home-horror")
        self.assertEqual(home.image_url, "https://img/wide.png")
        self.assertEqual(home.original_price, "$4.99")
        self.assertNotEqual(home.key, games[1].key)

    def test_expired_offer_ignored_and_free_price_hidden(self):
        payload = self.payload(
            element("Old", live=[("2026-10-01T15:00:00.000Z", "2026-10-08T15:00:00.000Z", 0)]),
            element("Freebie", live=[("2026-10-22T15:00:00.000Z", "2026-10-29T15:00:00.000Z", 0)], price=0),
        )
        games = parse_free_games(payload, NOW)
        self.assertEqual([g.title for g in games], ["Freebie"])
        self.assertIsNone(games[0].original_price)

    def test_empty_payload(self):
        self.assertEqual(parse_free_games({}, NOW), [])


class EmbedColorTests(unittest.TestCase):
    def test_colors(self):
        self.assertEqual(parse_color("#ff0000"), 0xFF0000)
        self.assertEqual(parse_color("0x00ff00"), 0x00FF00)
        self.assertEqual(parse_color("f00"), 0xFF0000)
        self.assertEqual(parse_color("piros"), 0xE74C3C)
        self.assertEqual(parse_color(None), 0x5865F2)
        self.assertIsNone(parse_color("nem-szin"))


class DatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "t.db")
        await self.db.connect()

    async def asyncTearDown(self):
        await self.db.close()
        self.tmp.cleanup()

    async def test_mutes(self):
        await self.db.set_mute(1, 2, 100)
        await self.db.set_mute(1, 3, None)
        self.assertEqual([r["user_id"] for r in await self.db.get_expired_mutes(150)], [2])
        await self.db.remove_mute(1, 2)
        self.assertIsNone(await self.db.get_mute(1, 2))
        self.assertIsNotNone(await self.db.get_mute(1, 3))

    async def test_epic_settings_and_posted(self):
        await self.db.set_epic_settings(1, 10, None, True)
        await self.db.set_epic_settings(1, 11, 5, False)
        row = await self.db.get_epic_settings(1)
        self.assertEqual((row["channel_id"], row["role_id"], row["include_upcoming"]), (11, 5, 0))
        await self.db.mark_epic_posted(1, ["a", "b"], 1000)
        self.assertEqual(await self.db.epic_posted_keys(1), {"a", "b"})
        self.assertTrue(await self.db.delete_epic_settings(1))
        self.assertFalse(await self.db.delete_epic_settings(1))


class FakeWS:
    def __init__(self):
        self.closed = False
        self.binary: list[bytes] = []
        self.text: list[str] = []

    async def send_bytes(self, data):
        self.binary.append(data)

    async def send_str(self, data):
        self.text.append(data)


class DaveSignallingTests(unittest.IsolatedAsyncioTestCase):
    def client(self):
        vc = webrtc_voice.WebRTCVoiceClient.__new__(webrtc_voice.WebRTCVoiceClient)
        vc.client = SimpleNamespace(user=SimpleNamespace(id=1557833786828288059))
        vc.channel = SimpleNamespace(id=1558113471973847999)
        vc.guild = SimpleNamespace(id=1558113471973847414)
        vc.dave_session = None
        vc.dave_protocol_version = 0
        vc._dave_pending_transitions = {}
        vc._dave_downgraded = False
        vc._ws = FakeWS()
        return vc

    async def test_identify_advertises_dave(self):
        self.assertEqual(webrtc_voice.MAX_DAVE_PROTOCOL_VERSION, davey.DAVE_PROTOCOL_VERSION)
        self.assertGreaterEqual(webrtc_voice.MAX_DAVE_PROTOCOL_VERSION, 1)

    async def test_session_description_sends_key_package(self):
        vc = self.client()
        await vc._handle_event({"op": webrtc_voice.OP_SESSION_DESCRIPTION, "d": {"dave_protocol_version": 1}})
        self.assertIsNotNone(vc.dave_session)
        self.assertEqual(vc._ws.binary[0][0], webrtc_voice.OP_MLS_KEY_PACKAGE)
        self.assertFalse(vc.can_encrypt)  # no group yet -> plain Opus passes through
        self.assertEqual(vc._encrypt_opus(b"\xf8\xff\xfe"), b"\xf8\xff\xfe")

    async def test_prepare_transition_replies_ready(self):
        vc = self.client()
        await vc._on_session_description({"dave_protocol_version": 1})
        await vc._handle_event({"op": webrtc_voice.OP_DAVE_PREPARE_TRANSITION, "d": {"transition_id": 7, "protocol_version": 1}})
        self.assertIn('"op": 23', vc._ws.text[-1])
        await vc._handle_event({"op": webrtc_voice.OP_DAVE_EXECUTE_TRANSITION, "d": {"transition_id": 7}})
        self.assertNotIn(7, vc._dave_pending_transitions)

    async def test_invalid_welcome_recovers(self):
        vc = self.client()
        await vc._on_session_description({"dave_protocol_version": 1})
        sent_before = len(vc._ws.binary)
        bogus = struct.pack(">H", 1) + bytes([webrtc_voice.OP_MLS_WELCOME]) + struct.pack(">H", 3) + b"garbage"
        await vc._handle_binary(bogus)
        self.assertIn('"op": 31', vc._ws.text[-1])
        self.assertGreater(len(vc._ws.binary), sent_before)  # fresh key package after reinit


if __name__ == "__main__":
    unittest.main()
