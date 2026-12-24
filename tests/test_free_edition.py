"""The edition without payments (GitHub): every server has every feature, and Premium is shown nowhere."""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


from bot.core import command_layout as layout  # noqa: E402
from bot.core.database import Database  # noqa: E402
from bot.dashboard.server import Dashboard, premium_perks  # noqa: E402
from config import Config  # noqa: E402


@unittest.skipUnless(Config.FREE_EDITION, "this is the full edition")
class FreeEdition(unittest.IsolatedAsyncioTestCase):
    async def test_every_server_has_everything(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Database(str(Path(folder) / "t.db"))
            await db.connect()
            try:
                self.assertTrue(await db.is_premium(1))
                self.assertEqual(await db.list_premium(), [])
            finally:
                await db.close()

    def test_nothing_is_for_sale(self):
        self.assertEqual((premium_perks(None), layout.PREMIUM), ([], set()))
        self.assertFalse(hasattr(Dashboard, "api_checkout"))
        self.assertFalse((ROOT / "bot/dashboard/static/premium.html").exists())


if __name__ == "__main__":
    unittest.main()
