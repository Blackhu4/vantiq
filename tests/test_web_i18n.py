"""Run the actual browser JavaScript without third-party frontend dependencies."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

from bot.dashboard.server import PREMIUM_PERKS, SCHEMA


class WebsiteTranslations(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node.js required for browser-script tests")
    def test_shipped_scripts(self):
        result = subprocess.run(
            ["node", str(Path(__file__).with_name("web_i18n.cjs"))],
            input=json.dumps({"schema": SCHEMA, "perks": PREMIUM_PERKS}),
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
