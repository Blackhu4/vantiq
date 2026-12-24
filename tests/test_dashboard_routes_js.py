"""Check actual dashboard navigation against a small isolated JS browser stub."""
import shutil
import subprocess
import unittest
from pathlib import Path


class DashboardRoutes(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node.js required")
    def test_server_picker_and_developer_directory(self):
        script = Path(__file__).with_name("dashboard_routes.cjs")
        proc = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=20)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
