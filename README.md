# MORE Grant Radar

Engine + read surfaces for More Therapy's grant-funding radar: every funding
route for MORE (Mindfulness-Oriented Recovery Enhancement) clinician training —
federal NOFOs, state pass-through, opioid-settlement funds, county RFPs,
foundations, workforce money — scored by likelihood × dollars and routed to a
play (Direct / Sub / Line-item / Grant).

**System of record = the Google Sheet.** This repo generates what the Sheet and
the static site consume. Humans own the `Team` tab; the engine owns everything
else. Full context: `MORE Grant Radar — Claude Code Handoff.md` in the OneDrive
deliverables folder.

## Layout

```
data/grants.json      engine-owned source of truth (rows + coverage + state directory)
data/radar.csv        generated — the Data_Auto payload (Sheet imports this)
data/archive.csv      expired/decided rows, with reasons (append-only)
data/seen_finds.json  dedup state (committed) — finding keys already surfaced via a review Issue
scripts/generate.py   grants.json → radar.csv + ics/ + site/index.html + setup.gs payloads
scripts/scan_grants_gov.py   Grants.gov Search2 sweep, diffs against known rows; --json → findings
scripts/scan_sam.py   SAM.gov contract sweep (needs SAM_API_KEY env var); --json → findings
scripts/winners_feed.py      L4: new SOR/RCORP/CCBHC-Expansion (93.696) awardees →
                             data/winners.csv; --json → findings. CCBHC = the funded
                             cohort for the SM-26-014/015 post-award play
data/profile.json     More Therapy's eligibility profile (registrations, certs, presence)
scripts/accelerators.py      writing accelerators — per-row eligibility label, registration
                             lead-time alert, tailored fit paragraph, deadline checklist
                             (imported by generate.py; the site renders each per opportunity)
scripts/partner_match.py     Partner Finder — matches each Sub/Line-item row to candidate
                             partner orgs from the MORE Contact Workflow's enriched export;
                             writes data/partners/ (GIT-IGNORED — contact PII, never on the site)
scripts/outreach_wave.py     turns a partner shortlist into per-contact draft emails →
                             data/waves/ (GIT-IGNORED — PII; DRAFTS ONLY, never auto-sent)
scripts/nofo_watch.py        change detection — fingerprints each row's NOFO page, diffs vs
                             data/nofo_snapshots.json, flags NEW/CHANGED/UNREACHABLE for review;
                             --json → changed/unreachable findings
scripts/radar_review.py      aggregator — merges the scanners' --json findings, dedups vs
                             data/seen_finds.json, writes the review-Issue body (CI only)
scripts/learning_loop.py     win/loss calibration — aggregates decided Team/archive outcomes
                             by channel/path/eligibility/category → data/learning_report.md
apps_script/setup.gs  one-shot Google Sheet builder (paste into Apps Script, run setup())
site/template.html    data-driven Cobalt ledger (design per Website Mockup)
site/index.html       generated — deployable to GitHub Pages
ics/                  generated — one .ics per dated row (all-day + −3d alarm)
.github/workflows/radar.yml  daily CI — rebuilds+publishes the site and runs the sweeps
                             and the paid checks, which edit grants.json
```

## Daily driver

```
python scripts/generate.py            # rebuild everything from grants.json
python scripts/scan_grants_gov.py    # what's new on Grants.gov (report only)
python scripts/winners_feed.py       # monthly: awardees for the contact pipeline
python scripts/nofo_watch.py --update # refresh NOFO change-detection baseline
python scripts/learning_loop.py      # win/loss calibration report
python scripts/finder_counts.py      # what the public finder lists today (report only; --list names the grants)
```

## v2: partner outreach + writing accelerators

Two capabilities layer on top of the radar, both reusing the MORE Contact
Workflow's enriched org universe:

1. **Partner Finder → outreach wave.** `partner_match.py` ranks contactable
   partner orgs for every Sub/Line-item opportunity (a for-profit LLC can't win
   these directly, so the play is to be the training line item on someone else's
   application). `outreach_wave.py` then drafts a grant-specific email per
   contact. Both write to git-ignored dirs (`data/partners/`, `data/waves/`) —
   contact PII never touches the public repo or site — and the wave is
   **drafts only**; the compliant send (CAN-SPAM footer, suppression) happens in
   the Contact Workflow's sender, or a human sends. A `partner_status` column
   feeds partner outcomes back for the learning loop.
2. **Writing accelerators** (`accelerators.py`, rendered on the site): each row
   shows whether More Therapy can apply directly vs. sub-only, a registration
   lead-time alert (SAM.gov / eRA Commons take weeks) when a deadline is near, a
   tailored MORE-fit paragraph a writer can drop into the application, and a
   deadline checklist. The evidence is `MORE_EVIDENCE`, checked against the
   published papers. The finder's evidence passage has the same two paragraphs
   of results, among others, and the partner emails give the results on opioid
   misuse in fewer words. To change a result, check it against its paper, have
   More Therapy confirm it, and change it everywhere it appears:
   `scripts/accelerators.py`, `scripts/outreach_wave.py`,
   `site/exhibit_e_language.json` and the tests that hold the words
   (`test_evidence.py`, `test_exhibit_e_language.py`).

The engine (Claude Code on Ty's machine) edits `data/grants.json` only after
verifying a row against its primary source, then runs `generate.py` and pushes.

## Update rails

- **Rail A (target):** push → `Data_Auto` reads `radar.csv` via `IMPORTDATA`
  (raw.githubusercontent URL, requires public repo) → Sheet + site update from
  one push. Set `RAW_CSV_URL` in `apps_script/setup.gs` and re-run `setup()`.
- **Rail B (works today):** Monday sync pastes `data/radar.csv` into `Data_Auto`
  (File → Import → Upload → Replace data at selected cell, ~60s).
- **Rail C:** Ty-owned Apps Script timer pulling the CSV.

## Self-updating radar (CI)

`.github/workflows/radar.yml` runs daily (11:00 UTC) and on demand, in two
sequential phases on one checkout:

1. **Refresh (always).** `generate.py --today <UTC today>` rebuilds the site,
   `radar.csv`, and `ics/`, then commits + pushes them as `radar-bot`. This is
   what keeps countdowns honest: the site reads `RADAR.today`, which is **baked
   at build time**, so without a daily rebuild every "due · Nd" countdown and the
   act-now 14/45-day groupings silently freeze at the last build date.
2. **Detect (surface for review).** The scanners run with `--json`
   (`scan_grants_gov`, `scan_sam`, `nofo_watch --update`, and `winners_feed` on
   the 1st), each emitting findings to `finds/`. `radar_review.py` dedups them
   against `data/seen_finds.json` and, only when there are new deltas, opens a
   GitHub **review Issue** listing each finding with its primary-source URL.
   `seen_finds.json` is committed only after the Issue is created, so a failed
   issue-create leaves those finds unseen for the next run.

Two rails stay intact:

- **Of the automatic runs, only the weekly and daily checks edit `grants.json`
  (verify-first).** They add or change a due date, a step's date, an opening date,
  an award amount or a rule only if it is on a page they opened. Notes and the
  date to look again are not compared with a page. A recorded rule stays for its
  round. The other scans only write generated files.
- **`partner_match` / `outreach_wave` stay local (PII).** They read the enriched
  contacts export and are out of scope for CI — they never run in the workflow.

## Pages, tests and the build guard

`generate.py` builds three pages into `docs/`, which GitHub Pages serves:

- `docs/index.html` is the internal Radar, for More Therapy's staff. It carries owner, status and next action.
- `docs/team/` is the team page, also for staff: every active grant, rated for More Therapy applying itself. It carries no owner data.
- `docs/providers/` is the grant finder, for healthcare organizations and open to the public. It lists only the
  Line-item, Sub and Direct/Sub grants, and only the fields `scripts/public_grants.py` allows it.

On grants from opioid settlement money (channel Settlement-state or Settlement-county), the finder shows Exhibit E
wording for applicants to paste. A fund paid for by a fee on opioid makers is not settlement money: it has the channel
State-fund and does not show it. The page takes the wording from `site/exhibit_e_language.json`: change it there,
never in `data/grants.json`. Keep the blanks `[N]` and `[ORGANIZATION]`. Never write "approved" or "pre-approved": Exhibit E
lists kinds of uses, not vendors or products, and `scripts/check_site.py` fails the build on those words in the wording
file, the page and the scripts that write it. It does not read the grants' summaries, because funders call their own
lists "approved uses". A test (`tests/test_exhibit_e_language.py`) also holds the evidence passage, word for word, to
the text that was checked against the papers, and refuses any other digit in the wording, apart from "8-session" and
"F.4". To change a figure, check the sentence against its paper, have it confirmed, and change it everywhere it
appears. The test misses figures written as words, so read for those.

Run both test suites before pushing:

```
python -m unittest discover -s tests -p "test_*.py"
node --test tests/*.test.mjs
```

On Windows, run the Python suite from Git Bash. From PowerShell the `bash` on PATH is the WSL launcher, so the
seven tests that run `scripts/build_site.sh` are skipped; the suite still ends `OK`.

The daily job builds the site through `scripts/build_site.sh`. When `generate.py` or `scripts/check_site.py` fails,
the script puts the previously published pages, calendars, `radar.csv`, `archive.csv` and `setup.gs` back, so nothing
half-built is published. The run then ends red, even if a later build in the same run passes.

## The two paid checks

Both read grants on the funders' own pages through the Anthropic API, and stamp what they did and what it cost in
`data/runs.json`.

- **Weekly:** `scripts/ai_pass.py` verifies new leads, re-checks ten rows and looks for new grants in five states. It
  stops at about `AI_PASS_MAX_USD` a run (default 8).
- **Daily:** `scripts/daily_recheck.py` re-reads a 21st of the customer page. Grants with a sign go first: a changed
  page (`data/row_flags.json`), a dead link (`data/dead_links.json`), a look-again date that has passed, 26 days
  without a reading, a deadline that has passed. Then come the ones read longest ago. It stops at about
  `DAILY_RECHECK_MAX_USD` a day (default 1), and pauses when both checks together have spent `AI_MONTH_MAX_USD` in
  30 days (default 65). It does not run on the weekly check's day.

The limits are repository variables (Settings > Secrets and variables > Actions > Variables). "About", because a
conversation that crosses the line is finished. To see what the daily check would read today, without spending
anything: `python scripts/daily_recheck.py --dry-run`.

When more than 1 grant in 20 has gone 30 days unread, and two weeks have not made it better, the daily check reports
"behind" in the Radar's health list and in the problem email. If the reason says that the money paid for only some of
the day's grants, raise `DAILY_RECHECK_MAX_USD`. If not, look for grants whose sites never open for the reader: the
notes in `data/runs.json` name them.

A file named `agent/AI_PASS_OFF` switches both checks off while it is in the repository. Delete it to switch them
back on.

## Subcontract / post-award tracking

Some rows aren't ours to apply for, but MORE can be a named EBP/training partner
on the awardees' work — the real moment is *after* the award list publishes, not
the application deadline. Set `subcontract_path: true` + `award_date` (the award
announcement, e.g. SM-26-014's `2026-11-15`) on those rows; optional `prep_needed`
and `funded_list_source` note the pitch to have ready and where to find the funded
orgs. `generate.py` then computes `outreach_by` (award_date − ~5 weeks), and the
whole pipeline switches these rows to that date: the site shows a "Post-award play"
treatment instead of the misleading application-deadline countdown, the `.ics`
reminder lands on `outreach_by`, "act now" keys off it, and the row survives past
its application deadline (it expires at award_date + 60d, not the deadline).

To close the loop, `winners_feed.py` tracks the CCBHC-Expansion assistance listing
(**93.696**), so once SAMHSA's awards post to USASpending the funded ~94 clinics
surface automatically for warm outreach — no manual dashboard check.

## Non-negotiables

Primary sources only (no grantfinder/grantsights/grantarchive). Verify before a
row enters `grants.json` — `generate.py` refuses rows without a primary URL +
`last_verified` stamp. Expired rows move to `data/archive.csv` with a reason,
never silently deleted. Machines own Data_Auto; humans own Team.
