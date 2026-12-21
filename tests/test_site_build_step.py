"""scripts/build_site.sh, which both generator steps of .github/workflows/radar.yml call, run in a throwaway git repository.

A stand-in named `python` takes the place of the generator, the site check and the run log, so each test can make
any one of them fail. What is checked is the script itself: when a build or a check fails, the previous pages are
put back and the flag is written, even when a helper in the failure branch fails too.
"""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/radar.yml"
SCRIPT = "scripts/build_site.sh"
GENERATOR_STEPS = ("Refresh site", "Rebuild site with new leads and run stamps")
BASH = shutil.which("bash")
GIT = shutil.which("git")

COMMITTED = {
    "docs/index.html": "published",
    "ics/a.ics": "calendar",
    "apps_script/setup.gs": "setup\n",
    "data/radar.csv": "grant_id\n",
    "data/archive.csv": "grant_id\n",
    "data/runs.json": "[]",
}
RESTORED = ["docs", "ics", "apps_script", "data/radar.csv", "data/archive.csv"]

STUB_PYTHON = """#!/usr/bin/env bash
case "$1" in
  scripts/generate.py)
    printf 'half-built' > docs/index.html
    mkdir -p docs/providers
    printf 'new' > docs/providers/index.html
    printf 'half-built' > ics/a.ics
    printf 'new' > ics/new.ics
    printf 'rebuilt\\n' >> apps_script/setup.gs
    printf 'rebuilt\\n' >> data/radar.csv
    printf 'rebuilt\\n' >> data/archive.csv
    exit "$GENERATE_EXIT" ;;
  scripts/check_site.py)
    exit "$CHECK_EXIT" ;;
  scripts/runlog.py)
    exit "$RUNLOG_EXIT" ;;
  *)
    echo "stub python: unexpected arguments: $*" >&2
    exit 99 ;;
esac
"""

# Every git call and every bash run in this file starts from this environment. Without the GIT_ variables, a suite
# run from a git hook (which sets GIT_DIR and GIT_WORK_TREE) cannot reach the real repository.
BASE_ENV = {name: value for name, value in os.environ.items()
            if not name.startswith("GIT_")
            and name not in ("GITHUB_ENV", "GENERATE_EXIT", "CHECK_EXIT", "RUNLOG_EXIT")}


def reason_to_skip():
    """Why these tests cannot run here, or None when they can."""
    if not (BASH and GIT):
        return "needs bash and git on PATH to run scripts/build_site.sh"
    unreadable = f"the bash on PATH ({BASH}) cannot read this machine's file paths; run the tests from Git Bash"
    # The probe works in the system's temporary folder, which is never removed: after the WSL launcher has run in a
    # folder, Windows can refuse for a moment to remove that folder.
    folder = tempfile.gettempdir()
    handle, probe = tempfile.mkstemp(prefix="site-build-probe-", suffix=".txt", dir=folder)
    os.close(handle)
    try:
        # The same path form run_build gives bash for the script: relative to the working folder.
        result = subprocess.run([BASH, "-c", 'test -f "$1"', "_", os.path.basename(probe)], cwd=folder,
                                env=BASE_ENV, capture_output=True, check=False)
    except OSError:
        return unreadable
    finally:
        try:
            os.remove(probe)
        except OSError:
            pass
    return unreadable if result.returncode != 0 else None


SKIP_REASON = reason_to_skip()


def git(repo, *args):
    return subprocess.run([GIT, *args], cwd=repo, env=BASE_ENV, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", check=True).stdout


@unittest.skipIf(SKIP_REASON, SKIP_REASON)
class SiteBuildStepTests(unittest.TestCase):
    def run_build(self, generate=0, check=0, runlog=0, prepare=None, github_env="file"):
        """Run scripts/build_site.sh in a fresh throwaway repository; return (result, repo, flag text).

        github_env: "file" points GITHUB_ENV at an empty file, "unset" leaves it out of the environment, and
        "unwritable" points it at a file inside a folder that does not exist.
        """
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        top = Path(directory.name)
        repo = top / "repo"
        repo.mkdir()
        git(repo, "init", "-q")
        git(repo, "config", "core.autocrlf", "false")
        git(repo, "config", "user.name", "Site build step test")
        git(repo, "config", "user.email", "site-build-step-test@example.invalid")
        git(repo, "config", "commit.gpgsign", "false")
        for name, content in COMMITTED.items():
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_text(content, encoding="utf-8", newline="\n")
        (repo / SCRIPT).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / SCRIPT, repo / SCRIPT)
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "published pages")
        if prepare:
            prepare(repo)
        stubs = top / "stubs"
        stubs.mkdir()
        (stubs / "python").write_text(STUB_PYTHON, encoding="utf-8", newline="\n")
        os.chmod(stubs / "python", 0o755)
        flag = top / "github_env"
        env = dict(BASE_ENV)
        env.update({
            "PATH": str(stubs) + os.pathsep + BASE_ENV.get("PATH", ""),
            "GENERATE_EXIT": str(generate),
            "CHECK_EXIT": str(check),
            "RUNLOG_EXIT": str(runlog),
        })
        if github_env == "file":
            flag.write_text("", encoding="utf-8")
            env["GITHUB_ENV"] = flag.as_posix()
        elif github_env == "unwritable":
            env["GITHUB_ENV"] = (top / "no such folder" / "github_env").as_posix()
        elif github_env != "unset":
            raise ValueError(f"unknown github_env {github_env!r}")
        # The workflow's own command, `bash scripts/build_site.sh`, from the repository's root: plain bash, so the
        # script's own `set -eo pipefail` is what applies.
        result = subprocess.run([BASH, SCRIPT], cwd=repo, env=env, capture_output=True,
                                text=True, encoding="utf-8", errors="replace", check=False)
        flag_text = flag.read_text(encoding="utf-8") if flag.exists() else ""
        return result, repo, flag_text

    def assert_previous_pages_back(self, result, repo):
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertEqual((repo / "docs/index.html").read_text(encoding="utf-8"), "published", output)
        self.assertEqual((repo / "ics/a.ics").read_text(encoding="utf-8"), "calendar", output)
        self.assertFalse((repo / "docs/providers/index.html").exists(), output)
        self.assertFalse((repo / "ics/new.ics").exists(), output)
        self.assertEqual(git(repo, "status", "--porcelain", "--", *RESTORED), "", output)

    def test_both_generator_steps_call_the_one_script(self):
        lines = WORKFLOW.read_text(encoding="utf-8").splitlines()
        for name in GENERATOR_STEPS:
            with self.subTest(step=name):
                starts = [i for i, line in enumerate(lines) if line.strip() == f"- name: {name}"]
                self.assertEqual(len(starts), 1, f"step {name!r} found {len(starts)} times in {WORKFLOW.name}")
                step_indent = len(lines[starts[0]]) - len(lines[starts[0]].lstrip())
                runs = []
                for line in lines[starts[0] + 1:]:
                    if line.strip() and len(line) - len(line.lstrip()) <= step_indent:
                        break   # the next step, or the end of the steps list
                    if line.strip().startswith("run:"):
                        runs.append(line.strip())
                self.assertEqual(runs, [f"run: bash {SCRIPT}"])

    def test_a_healthy_build_is_left_for_the_commit_step(self):
        result, repo, flag = self.run_build()
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertEqual((repo / "docs/index.html").read_text(encoding="utf-8"), "half-built", output)
        self.assertTrue((repo / "docs/providers/index.html").exists(), output)
        self.assertEqual((repo / "ics/a.ics").read_text(encoding="utf-8"), "half-built", output)
        for name in ("apps_script/setup.gs", "data/radar.csv", "data/archive.csv"):
            self.assertTrue((repo / name).read_text(encoding="utf-8").endswith("rebuilt\n"), name)
        self.assertNotIn("SITE_CHECK_FAILED", flag, output)

    def test_a_failed_build_puts_the_previous_pages_back(self):
        result, repo, flag = self.run_build(generate=1)
        self.assert_previous_pages_back(result, repo)
        self.assertIn("SITE_CHECK_FAILED=1", flag, result.stdout + result.stderr)

    def test_a_failed_check_puts_the_previous_pages_back(self):
        result, repo, flag = self.run_build(check=1)
        self.assert_previous_pages_back(result, repo)
        self.assertIn("SITE_CHECK_FAILED=1", flag, result.stdout + result.stderr)

    def test_a_failed_build_is_still_held_back_when_the_stamp_cannot_be_written(self):
        result, repo, flag = self.run_build(generate=1, runlog=1)
        self.assert_previous_pages_back(result, repo)
        self.assertIn("SITE_CHECK_FAILED=1", flag, result.stdout + result.stderr)
        self.assertIn("could not record the failed build", result.stdout + result.stderr)

    def test_a_failed_build_is_held_back_when_GITHUB_ENV_is_not_set(self):
        result, repo, _ = self.run_build(generate=1, github_env="unset")
        self.assert_previous_pages_back(result, repo)

    def test_a_failed_build_is_held_back_when_the_flag_cannot_be_written(self):
        result, repo, _ = self.run_build(generate=1, github_env="unwritable")
        self.assert_previous_pages_back(result, repo)
        self.assertIn("could not record that the site was held back", result.stdout + result.stderr)

    def test_one_path_that_cannot_be_restored_does_not_stop_the_others(self):
        def untrack_setup(repo):
            git(repo, "rm", "-q", "--cached", "apps_script/setup.gs")
            git(repo, "commit", "-q", "-m", "setup.gs no longer tracked")

        result, repo, flag = self.run_build(generate=1, prepare=untrack_setup)
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertEqual((repo / "docs/index.html").read_text(encoding="utf-8"), "published", output)
        self.assertEqual((repo / "ics/a.ics").read_text(encoding="utf-8"), "calendar", output)
        # The two paths restored after the one that fails.
        for name in ("data/radar.csv", "data/archive.csv"):
            self.assertEqual((repo / name).read_text(encoding="utf-8"), COMMITTED[name], output)
        self.assertFalse((repo / "docs/providers/index.html").exists(), output)
        self.assertFalse((repo / "ics/new.ics").exists(), output)
        self.assertIn("SITE_CHECK_FAILED=1", flag, output)
        self.assertIn("could not restore apps_script/setup.gs", output)


if __name__ == "__main__":
    unittest.main()
