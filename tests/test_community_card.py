"""The community card (ui/community-card.js): Discord and GitHub star, once per app version.

Run: python3 -m unittest discover -s tests -p "test_community_card.py"
"""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


@unittest.skipUnless(shutil.which("node"), "Node checks ui/community-card.js behavior")
class CommunityCardTests(unittest.TestCase):
    def test_frontend_card_behavior(self):
        result = subprocess.run(["node", "--test", str(ROOT / "tests" / "community_card.cjs")],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
