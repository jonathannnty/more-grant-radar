# The site build step: run the generator and the site check, and keep the previously published pages if either fails.
# Both generator steps of .github/workflows/radar.yml (Refresh site, and Rebuild site with new leads and run stamps) call it.
# Nothing after a failure may end it early: every command in the failure branch either cannot fail or is followed by ||.
# Any failed build in a run marks the whole run red, even if a later build in the same run passes.
set -eo pipefail
failed=""
if ! python scripts/generate.py --today "$(date -u +%F)"; then
  failed=1
  python scripts/runlog.py check_site error --note "generate.py failed; previous pages kept" \
    || echo "::warning::could not record the failed build in data/runs.json"
elif ! python scripts/check_site.py; then
  failed=1
fi
if [ -n "$failed" ]; then
  echo "SITE_CHECK_FAILED=1" >> "${GITHUB_ENV:-/dev/null}" || echo "::warning::could not record that the site was held back"
  for path in docs ics apps_script/setup.gs data/radar.csv data/archive.csv; do
    git checkout -q HEAD -- "$path" || echo "::warning::could not restore $path"
  done
  git clean -fdq docs ics || echo "::warning::could not remove new files under docs or ics"
fi
