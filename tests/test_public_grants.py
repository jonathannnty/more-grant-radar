import json
import shutil
import subprocess
import sys
import tempfile
import unittest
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
            "last_verified": "2026-12-09", "owner": "private-owner",
            "next_action": "private-action", "contact": "private-contact",
            "notes": "private-note",
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copytree(ROOT / "scripts", root / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
            shutil.copytree(ROOT / "site", root / "site")
            (root / "data").mkdir()
            (root / "data/grants.json").write_text(json.dumps({"rows": [row]}), encoding="utf-8")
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
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            for route in ("index.html", "providers/index.html", "team/index.html"):
                html = (root / "docs" / route).read_text(encoding="utf-8")
                with self.subTest(route=route):
                    self.assertIn("public-example", html)
                    self.assertIn(source, html)
                    for sentinel in ("private-owner", "private-action", "private-contact", "private-note", "private-feed"):
                        self.assertNotIn(sentinel, html)


if __name__ == "__main__":
    unittest.main()
