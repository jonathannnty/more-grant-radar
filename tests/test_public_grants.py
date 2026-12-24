import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

SOURCE = "https://example.org/grant"
KIT = "https://example.org/private-kit"
OWNER_SENTINELS = ("private-owner", "private-action", "private-contact", "private-note", "private-feed",
                   "private-coverage", "private-run-note", "private-run-count")
PORTAL = "https://example.org/apply"
CLOSED_ROUND_NOTICE = "https://kendrickfoundation.org/wp-content/uploads/2026/01/RFP-MCMHTF-2026_FINAL-1.pdf"
CLOSED_ROUND_PORTAL = "https://smr.to/p107639"
# The seven fields the finder holds back: written as the team's working notes, shown on the team page only.
HELD_BACK = {
    "eligibility": "held-eligibility", "portal": f"Funder portal ({PORTAL}), held-portal",
    "accounts_needed": "held-accounts", "match_required": "held-match", "page_limit": "held-pages",
    "attachments": "held-attachments", "scoring_map": "held-scoring",
}


def grant(grant_id, path):
    return {
        "grant_id": grant_id, "name": "Public example", "funder": "Example agency",
        "channel": "Foundation", "state": "US", "path": path,
        "likelihood": 2, "heart": "Training budget", "source_url": SOURCE,
        "last_verified": "2026-12-09", "deadline": "2027-01-01", "owner": "private-owner",
        "next_action": "private-action", "contact": "private-contact",
        "notes": "private-note", "kit_url": KIT, "kit_type": "insert kit", **HELD_BACK,
    }


def build_site(root):
    """Copy scripts/ and site/ into root, write a two-grant data set, run the generator there."""
    shutil.copytree(ROOT / "scripts", root / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(ROOT / "site", root / "site")
    (root / "data").mkdir()
    (root / "data/grants.json").write_text(json.dumps({
        "rows": [grant("public-example", "Direct/Sub"), grant("direct-only-example", "Direct"),
                 dict(grant("closed-example", "Line-item"), deadline="2026-11-01")],
        "coverage": [{"channel": "Test", "phase": "notify", "contact": "private-coverage"}],
    }), encoding="utf-8")
    (root / "data/runs.json").write_text(json.dumps([{
        "phase": "notify", "ts": "2026-12-09T12:00:00Z", "status": "skipped",
        "note": "private-run-note", "counts": {"checked": 1, "contact": "private-run-count"},
    }]), encoding="utf-8")
    (root / "data/leads.json").write_text(json.dumps({"leads": [{
        "title": "A forecast", "source": "sam", "url": SOURCE, "status": "new",
        "nofo_url": SOURCE + "/notice", "cycle_watch": "2027-01-01", "forprofit_eligible": True,
    }]}), encoding="utf-8")
    (root / "data/team.csv").write_text(
        "grant_id,status,owner,next_action\npublic-example,Reviewing,private-owner,private-action\n",
        encoding="utf-8",
    )
    (root / "data/feed_url.txt").write_text("https://example.org/private-feed", encoding="utf-8")
    (root / "data/row_flags.json").write_text(json.dumps({"public-example": {
        "date": "2026-12-01", "added_dates": ["2027-01-15"], "url": SOURCE}}), encoding="utf-8")
    return subprocess.run(
        [sys.executable, "-B", "scripts/generate.py", "--today", "2026-12-09"],
        cwd=root, capture_output=True, text=True, encoding="utf-8", check=False,
        env={**os.environ, "RADAR_SITE_URL": "https://example.org/grant-radar"},
    )


# Runs the generator of the copy it sits in, with the team page's rating made to fail for one grant.
TEAM_RATING_FAULT = """import sys
from unittest import mock

sys.path.insert(0, "scripts")
import accelerators
import generate

rate = accelerators.direct_application_fit


def faulty(row, profile):
    if row["grant_id"] == "public-example":
        raise RuntimeError("team rating fault")
    return rate(row, profile)


sys.argv = ["generate.py", "--today", "2026-12-09"]
with mock.patch.object(accelerators, "direct_application_fit", faulty):
    generate.main()
"""
INTERNAL_EXTRAS = ("elig_label", "elig_note", "reg_alert", "fit_draft", "checklist")


def radar_rows(html):
    return {row["grant_id"]: row for row in json.JSONDecoder().raw_decode(html.split("const RADAR = ", 1)[1])[0]["rows"]}


def dashboard_data(html):
    return json.loads(re.search(r'<script type="application/json" id="grants">(.*?)</script>', html, re.DOTALL).group(1))


class PublicGrantTests(unittest.TestCase):
    row = grant("example", "Line-item")

    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.root = Path(cls.directory.name)
        cls.build = build_site(cls.root)

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def page(self, route):
        self.assertEqual(self.build.returncode, 0, self.build.stdout + self.build.stderr)
        return (self.root / "docs" / route).read_text(encoding="utf-8")

    def test_public_projection_omits_team_fields(self):
        from public_grants import public_grant

        grant = public_grant({
            "grant_id": "example", "name": "Public grant", "owner": "PRIVATE",
            "next_action": "PRIVATE", "contact": "PRIVATE", "notes": "PRIVATE",
            "milestones": [{"id": "loi", "label": "Letter of intent", "time_label": "5 p.m. CST", "contact": "PRIVATE"}],
        })
        self.assertEqual(grant["grant_id"], "example")
        self.assertEqual(grant["milestones"], [{"id": "loi", "label": "Letter of intent", "time_label": "5 p.m. CST"}])
        self.assertNotIn("PRIVATE", json.dumps(grant))

    def test_nested_items_keep_quote_and_drop_everything_else(self):
        from public_grants import finder_grant, public_grant

        row = dict(self.row,
                   requirements=[{"id": "license", "label": "State license", "quote": "Must hold a license",
                                  "contact": "private-contact"}],
                   milestones=[{"id": "loi", "label": "Letter of intent", "quote": "LOI due",
                                "contact": "private-contact"}],
                   page_flag={"date": "2026-12-01", "added_dates": ["2027-01-15"], "url": SOURCE})
        finder, team = finder_grant(row), public_grant(row)
        for name, grant in (("finder", finder), ("team", team)):
            with self.subTest(page=name):
                self.assertEqual(grant["requirements"][0]["quote"], "Must hold a license")
                self.assertEqual(grant["milestones"][0]["quote"], "LOI due")
                self.assertNotIn("contact", grant["requirements"][0])
                self.assertNotIn("contact", grant["milestones"][0])
        self.assertNotIn("page_flag", finder)
        self.assertEqual(team["page_flag"], {"date": "2026-12-01", "added_dates": ["2027-01-15"], "url": SOURCE})

    def test_a_rule_of_last_round_says_so(self):
        from public_grants import finder_grant, public_grant

        rule = {"id": "license", "label": "You must hold a state license.", "quote": "Must hold a license"}
        row = dict(self.row, last_deadline="2026-03-01", requirements=[rule, {**rule, "id": "history", "unconfirmed": "nofo_url"}])
        # Without a due date of an earlier round there was none that the rule could be from.
        first = finder_grant({k: v for k, v in row.items() if k != "last_deadline"})
        self.assertEqual(first["requirements"], [rule, {**rule, "id": "history"}])
        for none in ({}, {"requirements": None}):   # an earlier round, and no rules on record
            finder_grant({**self.row, "last_deadline": "2026-03-01", "nofo_url": SOURCE, **none})
        for name, grant in (("finder", finder_grant(row)), ("team", public_grant(row))):
            with self.subTest(page=name):
                self.assertEqual(grant["requirements"], [rule, {**rule, "id": "history", "label": "Last round’s rule: You must hold a state license."}])
        self.assertEqual(row["requirements"][1]["label"], rule["label"])

    def test_finder_fields_exclude_everything_forbidden(self):
        from public_grants import FINDER_FIELDS, FINDER_FORBIDDEN, finder_data

        self.assertFalse(set(FINDER_FIELDS) & set(FINDER_FORBIDDEN))
        self.assertFalse({"kit_type", "elig_label", "elig_note", "reg_alert"} & set(FINDER_FIELDS))
        data = finder_data([grant("a", "Line-item"), grant("b", "Direct"), grant("c", "Sub"), grant("d", "Direct/Sub")],
                           date(2026, 12, 9))
        self.assertEqual([row["grant_id"] for row in data["rows"]], ["a", "c", "d"])
        self.assertEqual((data["audience"], data["asOf"]), ("providers", "2026-12-09"))
        for name in FINDER_FORBIDDEN:
            self.assertNotIn(f'"{name}"', json.dumps(data))

    def test_finder_holds_back_the_team_working_notes(self):
        from public_grants import FINDER_DERIVED, FINDER_FIELDS, FINDER_HELD_BACK, finder_grant, public_grant

        self.assertEqual(set(FINDER_HELD_BACK), set(HELD_BACK))
        self.assertFalse(set(FINDER_HELD_BACK) & set(FINDER_FIELDS))
        self.assertEqual(FINDER_DERIVED, ("portal_url",))
        finder, team = finder_grant(self.row), public_grant(self.row)
        for name, value in HELD_BACK.items():
            with self.subTest(field=name):
                self.assertNotIn(name, finder)
                self.assertEqual(team[name], value)
        self.assertNotIn("held-", json.dumps(finder))
        self.assertNotIn("portal_url", team)

    def test_finder_keeps_only_the_address_of_the_application_portal(self):
        from public_grants import finder_grant

        for portal, expected in (
            ("Prior round guidance. Foundant application, https://www.example.org/Logon?urlkey=abc (linked from the page)",
             "https://www.example.org/Logon?urlkey=abc"),
            ("Neighborly (https://portal.example.org/City/Participant)", "https://portal.example.org/City/Participant"),
            ("http://example.org/first; then https://example.org/second", "http://example.org/first"),
            ("https:///apply, then https://example.org/apply", "https://example.org/apply"),
            (PORTAL, PORTAL),
            ("Email submission to the county grants office", None),
            ("ftp://example.org/apply", None),
            ("mailto:grants@example.org", None),
            ("https://", None),
            ("https:///apply", None),
            ("", None),
            (None, None),
            (["https://example.org/in-a-list"], None),
        ):
            with self.subTest(portal=portal):
                finder = finder_grant(dict(self.row, portal=portal))
                self.assertNotIn("portal", finder)
                if expected is None:
                    self.assertNotIn("portal_url", finder)
                else:
                    self.assertEqual(finder["portal_url"], expected)
        without = {key: value for key, value in self.row.items() if key != "portal"}
        self.assertNotIn("portal_url", finder_grant(without))

    # Morgan County's notice and portal addresses belong to its closed 2026-27 round.
    closed_round = dict(row, nofo_url=CLOSED_ROUND_NOTICE,
                        portal=f"Prior round or published program guidance. Smarter Select (2026 link: {CLOSED_ROUND_PORTAL})")

    def test_finder_drops_a_closed_rounds_notice_and_portal(self):
        from public_grants import FINDER_PAST_ROUND_LINKS, finder_grant

        self.assertEqual(FINDER_PAST_ROUND_LINKS, {CLOSED_ROUND_NOTICE, CLOSED_ROUND_PORTAL})
        finder = finder_grant(self.closed_round)
        self.assertNotIn("nofo_url", finder)
        self.assertNotIn("portal_url", finder)
        self.assertEqual(finder["source_url"], SOURCE)

    def test_finder_drops_the_notice_that_last_rounds_rules_came_from(self):
        from public_grants import finder_grant

        notice, own = "https://example.org/rfp-2026.pdf", "https://example.org/rfp-2027.pdf"
        rule = {"id": "license", "label": "You must hold a state license.", "quote": "Must hold a license", "source_url": notice}
        for label, mark, address, offered in (
                ("the rule holds in this round", None, notice, notice),
                ("it waits for this round's notice", "nofo_url", notice, None),
                ("the same address with a slash", "nofo_url", notice + "/", None),
                ("this round has its own notice", "nofo_url", own, own),
                ("it waits for another page", "other", notice, notice)):
            with self.subTest(label):
                row = dict(self.row, nofo_url=address, requirements=[dict(rule, unconfirmed=mark), "typed by hand"])
                self.assertEqual(finder_grant(row)["nofo_url"], address)   # no earlier round is on record
                row["last_deadline"] = "2026-03-01"
                self.assertEqual((finder_grant(row).get("nofo_url"), finder_grant(row)["source_url"]), (offered, SOURCE))
        # One page can be the grant's web page and its notice: the finder still leads there.
        both = finder_grant(dict(self.row, nofo_url=SOURCE, last_deadline="2026-03-01", requirements=[dict(rule, source_url=SOURCE, unconfirmed="nofo_url")]))
        self.assertEqual((both.get("nofo_url"), both["source_url"]), (None, SOURCE))
        # A waiting rule without its page must not stop the build.
        bare = finder_grant(dict(self.row, nofo_url=notice, last_deadline="2026-03-01", requirements=[dict(rule, source_url=None, unconfirmed="nofo_url")]))
        self.assertEqual(bare["nofo_url"], notice)

    def test_finder_shows_a_new_rounds_addresses(self):
        from public_grants import finder_grant

        finder = finder_grant(dict(self.closed_round, nofo_url="https://example.org/rfp-2027.pdf",
                                   portal="Smarter Select (https://smr.to/p200000)"))
        self.assertEqual(finder["nofo_url"], "https://example.org/rfp-2027.pdf")
        self.assertEqual(finder["portal_url"], "https://smr.to/p200000")

    def test_finder_takes_the_next_rounds_portal_address_after_the_closed_ones(self):
        from public_grants import finder_grant

        next_round = "https://smr.to/p200000"
        for portal, expected in (
            (f"Smarter Select (2026 link: {CLOSED_ROUND_PORTAL}; 2027 link: {next_round})", next_round),
            (f"Smarter Select ({next_round})", next_round),
            (f"Smarter Select ({next_round}/)", next_round + "/"),
        ):
            with self.subTest(portal=portal):
                self.assertEqual(finder_grant(dict(self.closed_round, portal=portal)).get("portal_url"), expected)

    def test_finder_drops_a_closed_rounds_address_with_a_trailing_slash_or_period(self):
        from public_grants import finder_grant

        for mark in ("/", "."):
            with self.subTest(mark=mark):
                finder = finder_grant(dict(self.closed_round, nofo_url=CLOSED_ROUND_NOTICE + mark,
                                           portal=f"Smarter Select at {CLOSED_ROUND_PORTAL}{mark}"))
                self.assertNotIn("nofo_url", finder)
                self.assertNotIn("portal_url", finder)

    def test_team_page_keeps_the_closed_rounds_links(self):
        from public_grants import team_data

        team = team_data([self.closed_round], date(2026, 12, 22))["rows"][0]
        self.assertEqual(team["nofo_url"], CLOSED_ROUND_NOTICE)
        self.assertEqual(team["portal"], self.closed_round["portal"])

    def test_finder_row_carries_no_closed_round_address_and_the_team_page_keeps_them(self):
        from public_grants import finder_grant, team_data

        # The weekly check may also write the closed round's RFP, one of the row's fetched pages, into source_url.
        for source in (CLOSED_ROUND_NOTICE, CLOSED_ROUND_PORTAL + "/"):
            with self.subTest(source_url=source):
                row = dict(self.closed_round, source_url=source)
                finder = json.dumps(finder_grant(row))
                for address in (CLOSED_ROUND_NOTICE, CLOSED_ROUND_PORTAL):
                    self.assertNotIn(address, finder)
                team = team_data([row], date(2026, 12, 22))["rows"][0]
                self.assertEqual((team["nofo_url"], team["source_url"], team["portal"]),
                                 (CLOSED_ROUND_NOTICE, source, row["portal"]))

    def test_finder_data_lists_only_provider_routes(self):
        from public_grants import finder_data

        rows = [dict(self.row, grant_id="a", path="Direct"), dict(self.row, grant_id="b", path="Sub")]
        self.assertEqual([r["grant_id"] for r in finder_data(rows, date(2026, 12, 20))["rows"]], ["b"])

    def test_closed_grants_keep_id_name_and_deadline_for_provider_routes(self):
        from public_grants import closed_grants

        expired = [{"grant_id": "x", "name": "X", "deadline": "2026-12-14", "path": "Line-item", "heart": "internal"},
                   {"grant_id": "y", "name": "Y", "deadline": "2026-11-01", "path": "Direct"}]
        self.assertEqual(closed_grants(expired), [{"grant_id": "x", "name": "X", "deadline": "2026-12-14"}])

    def test_payload_escapes_html_script_end(self):
        from public_grants import encode_public_payload

        data = {"title": "Grant </script> & support"}
        encoded = encode_public_payload(data)
        self.assertNotIn("</script>", encoded.lower())
        self.assertEqual(json.loads(encoded), data)

    def test_finder_and_team_page_never_embed_team_export_or_feed(self):
        for route in ("providers/index.html", "team/index.html"):
            html = self.page(route)
            with self.subTest(route=route):
                self.assertIn("public-example", html)
                self.assertIn(SOURCE, html)
                for sentinel in OWNER_SENTINELS:
                    self.assertNotIn(sentinel, html)
                for row in dashboard_data(html)["rows"]:   # keys, not text: the page has role="status"
                    self.assertFalse({"owner", "status", "next_action", "notes", "contact"} & set(row))
                self.assertNotIn('href="data:image/svg', html)
        providers, team = self.page("providers/index.html"), self.page("team/index.html")
        self.assertIn('href="../assets/more-favicon.ico"', providers)
        self.assertIn('href="../assets/more-favicon.png"', providers)
        self.assertNotIn('href="../team/"', providers)
        self.assertNotIn('href="../"', providers)
        self.assertIn('href="../"', team)
        self.assertNotIn('class="stats"', providers)
        self.assertNotIn('class="section-label"', providers)
        self.assertIn('property="og:url" content="https://example.org/grant-radar/providers/"', providers)
        self.assertIn('property="og:image" content="https://example.org/grant-radar/assets/provider-share.png"', providers)
        self.assertIn('class="stats"', team)
        self.assertNotIn('property="og:image"', team)
        for name in ("more-favicon.png", "provider-share.png", "inter-latin.woff2"):
            self.assertEqual((self.root / "docs/assets" / name).read_bytes(), (self.root / "site" / name).read_bytes())

    def test_finder_data_has_no_kit_address_or_internal_scoring(self):
        from public_grants import FINDER_FORBIDDEN

        html = self.page("providers/index.html")
        self.assertNotIn("private-kit", html)
        self.assertNotIn("direct-only-example", html)
        data = dashboard_data(html)
        rows = data["rows"]
        self.assertEqual([row["grant_id"] for row in rows], ["public-example"])
        for name in FINDER_FORBIDDEN:
            self.assertNotIn(name, rows[0])
        self.assertEqual(data["closed"], [{"grant_id": "closed-example", "name": "Public example", "deadline": "2026-11-01"}])
        team_rows = dashboard_data(self.page("team/index.html"))["rows"]
        self.assertEqual({row["grant_id"] for row in team_rows}, {"public-example", "direct-only-example"})

    def test_built_finder_holds_back_the_working_notes_and_the_team_page_keeps_them(self):
        html = self.page("providers/index.html")
        self.assertNotIn("held-", html)
        row = dashboard_data(html)["rows"][0]
        for name in HELD_BACK:
            self.assertNotIn(name, row)
        self.assertEqual(row["portal_url"], PORTAL)
        for row in dashboard_data(self.page("team/index.html"))["rows"]:
            self.assertEqual({name: row.get(name) for name in HELD_BACK}, HELD_BACK)
            self.assertNotIn("portal_url", row)

    def test_only_the_finder_carries_the_application_wording(self):
        wording = json.loads((ROOT / "site/exhibit_e_language.json").read_text(encoding="utf-8"))
        self.assertEqual(dashboard_data(self.page("providers/index.html"))["language"], wording)
        self.assertNotIn("language", dashboard_data(self.page("team/index.html")))
        self.assertNotIn(wording["heading"], self.page("index.html"))

    def test_original_radar_keeps_owner_status_feed_and_kit_link(self):
        html = self.page("index.html")
        payload, _ = json.JSONDecoder().raw_decode(html.split("const RADAR = ", 1)[1])
        row = next(row for row in payload["rows"] if row["grant_id"] == "public-example")
        self.assertEqual((row["status"], row["owner"], row["next_action"]), ("Reviewing", "private-owner", "private-action"))
        self.assertEqual(row["kit_url"], KIT)
        other = next(row for row in payload["rows"] if row["grant_id"] == "direct-only-example")
        self.assertEqual((other["status"], other["owner"], other["next_action"]), ("New", "", ""))
        self.assertIn('const TEAM_FEED_URL = "https://example.org/private-feed";', html)
        for marker in ('id="fOwner"', 'id="fStatus"', "function statusBlock(r)", "liveOverlay();",
                       "detailCell('Next action'", 'class="kitbtn"', "const OWNER_LIST = "):
            self.assertIn(marker, html)
        self.assertEqual(payload["leads"][0]["source"], "sam")
        self.assertEqual(payload["leads"][0]["nofo_url"], SOURCE + "/notice")
        self.assertEqual(payload["leads"][0]["cycle_watch"], "2027-01-01")
        self.assertTrue(payload["leads"][0]["forprofit_eligible"])

    def test_only_the_finder_may_be_indexed(self):
        noindex = '<meta name="robots" content="noindex, nofollow">'
        self.assertIn(noindex, self.page("index.html"))
        self.assertIn(noindex, self.page("team/index.html"))
        self.assertNotIn("noindex", self.page("providers/index.html"))

    def test_calendars_use_crlf_once(self):
        self.page("index.html")
        for name in ("docs/deadlines.ics", "ics/public-example.ics"):
            calendar = (self.root / name).read_bytes()
            self.assertTrue(calendar.startswith(b"BEGIN:VCALENDAR\r\n"))
            self.assertNotIn(b"\r\r\n", calendar)

    def test_generated_site_passes_its_own_check(self):
        self.page("index.html")
        result = subprocess.run([sys.executable, "-B", "scripts/check_site.py", "--no-record"],
                                cwd=self.root, capture_output=True, text=True, encoding="utf-8", check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_check_fails_on_each_kind_of_damage(self):
        self.page("index.html")
        finder = self.root / "docs/providers/index.html"
        good = finder.read_text(encoding="utf-8")
        damage = {
            "data carries kit_url": good.replace('"grant_id": "public-example"', '"grant_id": "public-example", "kit_url": "x"'),
            "data carries owner": good.replace('"grant_id": "public-example"', '"grant_id": "public-example", "owner": "x"'),
            "embedded data does not parse": good.replace('{"audience"', '{audience'),
            "refers to ../assets/missing.css": good.replace("../assets/providers.css", "../assets/missing.css"),
            "has a noindex instruction": good.replace("<title>", '<meta name="robots" content="noindex"><title>'),
            "loads a script from another site (https://cdn.example.org/tracker.js)": good.replace(
                "<title>", '<script src="https://cdn.example.org/tracker.js"></script><title>'),
            "loads a script from another site (//cdn.example.org/tracker.js)": good.replace(
                "<title>", '<script async src="//cdn.example.org/tracker.js"></script><title>'),
            "loads a script from another site (http://cdn.example.org/spaced.js)": good.replace(
                "<title>", '<script src = "http://cdn.example.org/spaced.js"></script><title>'),
            "closed entry carries source_url": good.replace(
                '"grant_id": "closed-example"', '"grant_id": "closed-example", "source_url": "x"'),
            "row has route Direct": good.replace('"path": "Direct/Sub"', '"path": "Direct"'),
            "row carries unexpected key eligibility": good.replace(
                '"grant_id": "public-example"', '"grant_id": "public-example", "eligibility": "x"'),
            "row carries unexpected key page_flag": good.replace(
                '"grant_id": "public-example"', '"grant_id": "public-example", "page_flag": {"date": "2026-12-01"}'),
            "requirements item carries unexpected key reviewer": good.replace(
                '"grant_id": "public-example"',
                '"grant_id": "public-example", "requirements": [{"id": "a", "label": "A", "reviewer": "x"}]'),
            "milestones item carries unexpected key reviewer": good.replace(
                '"grant_id": "public-example"',
                '"grant_id": "public-example", "milestones": [{"id": "a", "label": "A", "reviewer": "x"}]'),
        }
        try:
            for message, html in damage.items():
                with self.subTest(message=message):
                    self.assertNotEqual(html, good)
                    finder.write_text(html, encoding="utf-8")
                    result = subprocess.run([sys.executable, "-B", "scripts/check_site.py", "--no-record"],
                                            cwd=self.root, capture_output=True, text=True, encoding="utf-8", check=False)
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertIn("FAIL providers/index.html: " + message, result.stdout)
        finally:
            finder.write_text(good, encoding="utf-8")

    def check_finder(self, html):
        """Write html as the finder, run the check without a stamp, put the good page back."""
        finder = self.root / "docs/providers/index.html"
        good = finder.read_text(encoding="utf-8")
        try:
            finder.write_text(html, encoding="utf-8")
            return subprocess.run([sys.executable, "-B", "scripts/check_site.py", "--no-record"],
                                  cwd=self.root, capture_output=True, text=True, encoding="utf-8", check=False)
        finally:
            finder.write_text(good, encoding="utf-8")

    def test_script_with_only_data_src_is_not_an_external_script(self):
        good = self.page("providers/index.html")
        html = good.replace("<title>", '<script data-src="https://cdn.example.org/lazy.js"></script><title>')
        self.assertNotEqual(html, good)
        result = self.check_finder(html)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("check_site: ok", result.stdout)

    def test_script_with_only_data_src_is_an_inline_script(self):
        good = self.page("providers/index.html")
        html = good.replace("<title>", '<script data-src="https://cdn.example.org/lazy.js">'
                                       'const sheet = \'<link href="missing.css">\';</script><title>')
        self.assertNotEqual(html, good)
        result = self.check_finder(html)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("missing.css", result.stdout)
        self.assertIn("check_site: ok", result.stdout)

    def test_check_accepts_a_finder_row_with_no_notice_or_source_address(self):
        # What the finder publishes for a grant whose every link belongs to a closed round.
        good = self.page("providers/index.html")
        html = good.replace(f'"source_url": "{SOURCE}", ', "", 1)
        self.assertFalse({"nofo_url", "source_url"} & set(dashboard_data(html)["rows"][0]))
        result = self.check_finder(html)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("check_site: ok", result.stdout)

    def test_check_refuses_approved_in_the_finders_own_wording(self):
        good = self.page("providers/index.html")
        wording = "an allowable use under Exhibit E"
        self.assertIn(wording, good)
        damage = {
            "application language says approved": good.replace(wording, "an approved use under Exhibit E", 1),
            "application language says Pre-Approved": good.replace(wording, "a Pre-Approved use under Exhibit E", 1),
            "application language says preapproved": good.replace(wording, "preapproved under Exhibit E", 1),
            "page says approved": good.replace("</main>", "<p>MORE is approved under Exhibit E.</p></main>", 1),
        }
        for message, html in damage.items():
            with self.subTest(message=message):
                self.assertNotEqual(html, good)
                result = self.check_finder(html)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertEqual([line for line in result.stdout.splitlines() if line.startswith("FAIL ")],
                                 ["FAIL providers/index.html: " + message])

    def test_check_refuses_approved_in_the_scripts_that_write_the_finders_text(self):
        # Most of what a visitor reads around the passages is written by these two files.
        for name in ("dashboard.mjs", "grant-matching.mjs"):
            with self.subTest(script=name):
                script = self.root / "docs/assets" / name
                good = script.read_bytes()
                try:
                    script.write_bytes(good + b'\nconst note = "MORE is pre-approved under Exhibit E";\n')
                    result = self.check_finder(self.page("providers/index.html"))
                finally:
                    script.write_bytes(good)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertEqual([line for line in result.stdout.splitlines() if line.startswith("FAIL ")],
                                 [f"FAIL assets/{name}: says pre-approved"])

    def test_check_refuses_application_wording_with_a_part_missing(self):
        # The page's script needs every part: without one, a settlement grant's details do not open, or a
        # copy button copies nothing.
        good = self.page("providers/index.html")
        wording = dashboard_data(good)["language"]
        first, *others = wording["passages"]
        damage = {
            "no heading": {**wording, "heading": ""},
            "no guidance": {name: value for name, value in wording.items() if name != "guidance"},
            "empty guidance": {**wording, "guidance": []},
            "guidance that is not text": {**wording, "guidance": [{"text": "Match the letters"}]},
            "guidance as one sentence": {**wording, "guidance": "Match the letters"},
            "no passages": {name: value for name, value in wording.items() if name != "passages"},
            "empty passages": {**wording, "passages": []},
            "a passage without its label": {**wording, "passages": [{**first, "label": None}, *others]},
            "a passage without its text": {**wording, "passages": [*others, {**first, "text": " "}]},
            "two passages with one id": {**wording, "passages": [first, {**others[0], "id": first["id"]}, *others[1:]]},
            "a list in place of the wording": [wording],
        }
        for name, language in damage.items():
            with self.subTest(damage=name):
                html = good.replace(json.dumps(wording, ensure_ascii=False), json.dumps(language, ensure_ascii=False), 1)
                self.assertNotEqual(html, good)
                result = self.check_finder(html)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertEqual([line for line in result.stdout.splitlines() if line.startswith("FAIL ")],
                                 ["FAIL providers/index.html: application language is missing or incomplete"])

    def test_check_fails_when_the_application_wording_is_missing(self):
        good = self.page("providers/index.html")
        html = good.replace('"language": {', '"languages": {', 1)
        self.assertNotEqual(html, good)
        result = self.check_finder(html)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("FAIL providers/index.html: application language is missing or incomplete", result.stdout)

    def test_check_lets_a_grants_summary_name_the_settlements_approved_uses(self):
        # The automatic checks write these summaries, and "approved uses" is the settlement's own term.
        # Refusing it here would stop the whole site from updating.
        good = self.page("providers/index.html")
        html = good.replace('"grant_id": "public-example"',
                            '"grant_id": "public-example", "provider_summary": "The approved uses include training."', 1)
        self.assertNotEqual(html, good)
        result = self.check_finder(html)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_forbidden_key_fails_once(self):
        good = self.page("providers/index.html")
        damage = {
            "data carries kit_url": good.replace('"grant_id": "public-example"', '"grant_id": "public-example", "kit_url": "x"'),
            "data carries owner": good.replace('"grant_id": "public-example"', '"grant_id": "public-example", "owner": "x"'),
            "data carries heart": good.replace('"grant_id": "closed-example"', '"grant_id": "closed-example", "heart": "x"'),
        }
        for message, html in damage.items():
            with self.subTest(message=message):
                self.assertNotEqual(html, good)
                result = self.check_finder(html)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                failures = [line for line in result.stdout.splitlines() if line.startswith("FAIL ")]
                self.assertEqual(failures, ["FAIL providers/index.html: " + message])

    def test_check_reports_a_stamp_it_could_not_record(self):
        self.page("index.html")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copytree(ROOT / "scripts", root / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
            (root / "data/runs.json").mkdir(parents=True)   # a folder where the stamp file should be
            result = subprocess.run([sys.executable, "-B", "scripts/check_site.py", "--docs", str(self.root / "docs")],
                                    cwd=root, capture_output=True, text=True, encoding="utf-8", check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("check_site: ok", result.stdout)
        self.assertRegex(result.stderr, r"^check_site: could not record run \(.+\)\n$")

    def test_missing_asset_stops_the_build(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            build_site(root)
            (root / "site/providers.css").unlink()
            result = subprocess.run([sys.executable, "-B", "scripts/generate.py", "--today", "2026-12-09"],
                                    cwd=root, capture_output=True, text=True, encoding="utf-8", check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("missing site asset(s): providers.css", result.stdout + result.stderr)

    def test_missing_dashboard_template_stops_the_build(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            build_site(root)
            (root / "site/dashboard.html").unlink()
            result = subprocess.run([sys.executable, "-B", "scripts/generate.py", "--today", "2026-12-09"],
                                    cwd=root, capture_output=True, text=True, encoding="utf-8", check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("missing site asset(s): dashboard.html", result.stdout + result.stderr)

    def test_missing_application_wording_stops_the_build(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            build_site(root)
            (root / "site/exhibit_e_language.json").unlink()
            result = subprocess.run([sys.executable, "-B", "scripts/generate.py", "--today", "2026-12-09"],
                                    cwd=root, capture_output=True, text=True, encoding="utf-8", check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("missing site asset(s): exhibit_e_language.json", result.stdout + result.stderr)

    def test_a_fault_in_the_team_rating_leaves_the_internal_page_its_row_details(self):
        healthy = radar_rows(self.page("index.html"))
        self.assertTrue(healthy["public-example"]["fit_draft"])
        self.assertTrue(healthy["public-example"]["checklist"])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            build_site(root)
            (root / "fault.py").write_text(TEAM_RATING_FAULT, encoding="utf-8")
            result = subprocess.run([sys.executable, "-B", "fault.py"], cwd=root, capture_output=True, text=True,
                                    encoding="utf-8", check=False)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            internal = radar_rows((root / "docs/index.html").read_text(encoding="utf-8"))
            team = {row["grant_id"]: row for row in
                    dashboard_data((root / "docs/team/index.html").read_text(encoding="utf-8"))["rows"]}
        for grant_id in ("public-example", "direct-only-example"):
            with self.subTest(grant=grant_id):
                self.assertEqual({name: internal[grant_id][name] for name in INTERNAL_EXTRAS},
                                 {name: healthy[grant_id][name] for name in INTERNAL_EXTRAS})
        self.assertEqual(internal["public-example"]["team_fit"], "confirm")
        self.assertEqual(team["public-example"]["team_fit"], "confirm")
        self.assertEqual(internal["direct-only-example"]["team_fit"], healthy["direct-only-example"]["team_fit"])
        self.assertIn("team rating failed for public-example: RuntimeError: team rating fault", result.stdout)


if __name__ == "__main__":
    unittest.main()
