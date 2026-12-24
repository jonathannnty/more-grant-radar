"""scripts/scan_states.py: which pages the daily scan watches, and how closely."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import scan_states  # noqa: E402


class WatchListTests(unittest.TestCase):
    def test_any_new_funding_link_counts_on_an_opioid_funds_own_page(self):
        # On other pages a link must also name opioids, treatment or training, because an agency posts many kinds of
        # request. An opioid fund's own page can link to this and say no more.
        link = "2027 grant application https://example.org/apply"
        self.assertRegex(link, scan_states.SOLICIT)
        self.assertNotRegex(link, scan_states.RELEVANT)

        def closely(channel):
            row = {"state": "DE", "funder": "A fund", "source_url": "https://example.org/fund", "channel": channel}
            [page] = scan_states.watch_list({"rows": [row]}, [])
            return page["settlement"]

        for channel in ("Settlement-state", "Settlement-county", "State-fund"):
            with self.subTest(channel=channel):
                self.assertTrue(closely(channel))
        for channel in ("Federal-discretionary", "Workforce", None):
            with self.subTest(channel=channel):
                self.assertFalse(closely(channel))


if __name__ == "__main__":
    unittest.main()
