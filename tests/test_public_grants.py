import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))


class PublicGrantTests(unittest.TestCase):
    def test_public_projection_omits_team_fields(self):
        from public_grants import public_grant

        grant = public_grant({
            "grant_id": "example", "name": "Public grant", "owner": "PRIVATE",
            "next_action": "PRIVATE", "contact": "PRIVATE", "notes": "PRIVATE",
            "milestones": [{"id": "loi", "label": "Letter of intent", "contact": "PRIVATE"}],
        })
        self.assertEqual(grant["grant_id"], "example")
        self.assertEqual(grant["milestones"], [{"id": "loi", "label": "Letter of intent"}])
        self.assertNotIn("PRIVATE", json.dumps(grant))

    def test_payload_escapes_html_script_end(self):
        from public_grants import encode_public_payload

        data = {"title": "Grant </script> & support"}
        encoded = encode_public_payload(data)
        self.assertNotIn("</script>", encoded.lower())
        self.assertEqual(json.loads(encoded), data)

    def test_public_outputs_never_embed_team_export_or_feed(self):
        source = "https://example.org/grant"
        row = {
            "grant_id": "public-example", "name": "Public example", "funder": "Example agency",
            "channel": "Foundation", "state": "US", "path": "Direct",
            "likelihood": 2, "heart": "Training budget", "source_url": source,
            "last_verified": "2026-12-09", "deadline": "2027-01-01", "owner": "private-owner",
            "next_action": "private-action", "contact": "private-contact",
            "notes": "private-note",
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copytree(ROOT / "scripts", root / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
            shutil.copytree(ROOT / "site", root / "site")
            (root / "data").mkdir()
            (root / "data/grants.json").write_text(json.dumps({
                "rows": [row], "coverage": [{"channel": "Test", "phase": "notify", "contact": "private-coverage"}],
            }), encoding="utf-8")
            (root / "data/runs.json").write_text(json.dumps([{
                "phase": "notify", "ts": "2026-12-09T12:00:00Z", "status": "skipped",
                "note": "private-run-note", "counts": {"checked": 1, "contact": "private-run-count"},
            }]), encoding="utf-8")
            (root / "data/leads.json").write_text(json.dumps({"leads": [{
                "title": "A forecast", "source": "sam", "url": source, "status": "new",
                "nofo_url": source + "/notice", "cycle_watch": "2027-01-01", "forprofit_eligible": True,
            }]}), encoding="utf-8")
            (root / "data/team.csv").write_text(
                "grant_id,status,owner,next_action\npublic-example,Reviewing,private-owner,private-action\n",
                encoding="utf-8",
            )
            (root / "data/feed_url.txt").write_text("https://example.org/private-feed", encoding="utf-8")
            if not (root / "site/dashboard.html").exists():
                (root / "site/dashboard.html").write_text(
                    '<script type="application/json" id="grants">/*__DASHBOARD_DATA__*/</script>',
                    encoding="utf-8",
                )
            result = subprocess.run(
                [sys.executable, "-B", "scripts/generate.py", "--today", "2026-12-09"],
                cwd=root, capture_output=True, text=True, encoding="utf-8", check=False,
                env={**os.environ, "RADAR_SITE_URL": "https://example.org/grant-radar"},
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            for route in ("index.html", "providers/index.html", "team/index.html"):
                html = (root / "docs" / route).read_text(encoding="utf-8")
                with self.subTest(route=route):
                    self.assertIn("public-example", html)
                    self.assertIn(source, html)
                    for sentinel in ("private-owner", "private-action", "private-contact", "private-note", "private-feed",
                                     "private-coverage", "private-run-note", "private-run-count"):
                        self.assertNotIn(sentinel, html)
                if route == "providers/index.html":
                    self.assertIn('href="../assets/more-favicon.ico"', html)
                    self.assertIn('href="../assets/more-favicon.png"', html)
                    self.assertNotIn('href="../team/"', html)
                    self.assertNotIn('class="stats"', html)
                    self.assertNotIn('class="section-label"', html)
                    self.assertIn('property="og:url" content="https://example.org/grant-radar/providers/"', html)
                    self.assertIn('property="og:image" content="https://example.org/grant-radar/assets/provider-share.png"', html)
                if route == "team/index.html":
                    self.assertIn('class="stats"', html)
                    self.assertNotIn('property="og:image"', html)
                self.assertNotIn('href="data:image/svg', html)
            self.assertEqual((root / "docs/assets/more-favicon.png").read_bytes(),
                             (root / "site/more-favicon.png").read_bytes())
            self.assertEqual((root / "docs/assets/provider-share.png").read_bytes(),
                             (root / "site/provider-share.png").read_bytes())
            self.assertEqual((root / "docs/assets/inter-latin.woff2").read_bytes(),
                             (root / "site/inter-latin.woff2").read_bytes())
            legacy = (root / "docs/index.html").read_text(encoding="utf-8").split("const RADAR = ", 1)[1]
            payload, _ = json.JSONDecoder().raw_decode(legacy)
            self.assertEqual(payload["leads"][0]["source"], "sam")
            self.assertEqual(payload["leads"][0]["nofo_url"], source + "/notice")
            self.assertEqual(payload["leads"][0]["cycle_watch"], "2027-01-01")
            self.assertTrue(payload["leads"][0]["forprofit_eligible"])
            for name in ("docs/deadlines.ics", "ics/public-example.ics"):
                calendar = (root / name).read_bytes()
                self.assertTrue(calendar.startswith(b"BEGIN:VCALENDAR\r\n"))
                self.assertNotIn(b"\r\r\n", calendar)

    def test_verification_update_clears_metadata_from_previous_cycle(self):
        from ai_pass import apply_update

        source = "https://example.org/grant"
        row = {
            "grant_id": "example", "name": "Example", "funder": "Example agency", "channel": "Foundation",
            "state": "US", "path": "Direct", "likelihood": 2, "heart": "Training",
            "source_url": source, "last_verified": "2026-12-09",
            "deadline": "2026-12-10", "deadline_at": "2026-12-10T15:00:00-05:00",
            "timing_verified": True, "milestones": [{"id": "loi", "date": "2026-12-04"}],
        }
        data = {"rows": [row]}
        result = apply_update(data, {
            "grant_id": "example", "deadline": "2026-12-17",
            "evidence": {"deadline_quote": "December 17, 2026"},
        }, date(2026, 12, 9), {source}, set(), [])
        self.assertEqual(result, "example")
        self.assertEqual(row["deadline"], "2026-12-17")
        for key in ("deadline_at", "timing_verified", "milestones"):
            self.assertNotIn(key, row)


if __name__ == "__main__":
    unittest.main()
