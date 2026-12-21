"""The two generator steps of .github/workflows/radar.yml, run with bash -e in a throwaway git repository.

A stub named `python` stands in for the generator, the site check and the run log, so each test can make
any one of them fail. What is checked is the step body itself: when a build or a check fails, the previous
pages are put back and the flag is written, even when a helper in the failure branch fails too.
"""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/radar.yml"
GENERATOR_STEPS = ("Refresh site", "Rebuild site with new leads and run stamps")
BASH = shutil.which("bash")
GIT = shutil.which("git")

COMMITTED = {
    "docs/index.html": "published",
    "ics/a.ics": "calendar",
    "apps_script/setup.gs": "setup",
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
    printf 'new' > ics/new.ics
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


def run_block(workflow_text, step_name):
    """The text of a step's `run: |` block, with the block's indentation removed.

    Raises ValueError when the step is not found once, has no `run: |` line, or has an empty block.
    """
    lines = workflow_text.splitlines()
    starts = [i for i, line in enumerate(lines) if line.strip() == f"- name: {step_name}"]
    if len(starts) != 1:
        raise ValueError(f"step {step_name!r} found {len(starts)} times in {WORKFLOW.name}")
    step_indent = len(lines[starts[0]]) - len(lines[starts[0]].lstrip())
    run_at = None
    for i in range(starts[0] + 1, len(lines)):
        line = lines[i]
        indent = len(line) - len(line.lstrip())
        if line.strip() and indent <= step_indent:
            break   # the next step, or the end of the steps list
        if line.strip() == "run: |":
            run_at = i
            break
    if run_at is None:
        raise ValueError(f"step {step_name!r} has no 'run: |' line")
    run_indent = len(lines[run_at]) - len(lines[run_at].lstrip())
    body = []
    for line in lines[run_at + 1:]:
        if line.strip() and len(line) - len(line.lstrip()) <= run_indent:
            break
        body.append(line)
    while body and not body[-1].strip():
        body.pop()
    if not body:
        raise ValueError(f"step {step_name!r} has an empty run block")
    prefix = body[0][:len(body[0]) - len(body[0].lstrip())]
    if any(line.strip() and not line.startswith(prefix) for line in body):
        raise ValueError(f"step {step_name!r}: run block lines are not evenly indented")
    return "\n".join(line[len(prefix):] for line in body) + "\n"


def git(repo, *args):
    return subprocess.run([GIT, *args], cwd=repo, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", check=True).stdout


@unittest.skipUnless(BASH and GIT, "needs bash and git on PATH to run the workflow's step bodies")
class SiteBuildStepTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        text = WORKFLOW.read_text(encoding="utf-8")
        cls.blocks = {name: run_block(text, name) for name in GENERATOR_STEPS}

    def run_step(self, step_name, generate=0, check=0, runlog=0, prepare=None):
        """Run one step's block in a fresh throwaway repository; return (result, repo, flag text)."""
        block = self.blocks[step_name]
        self.assertIn("scripts/generate.py", block)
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
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "published pages")
        if prepare:
            prepare(repo)
        stubs = top / "stubs"
        stubs.mkdir()
        (stubs / "python").write_text(STUB_PYTHON, encoding="utf-8", newline="\n")
        os.chmod(stubs / "python", 0o755)
        script = top / "step.sh"
        script.write_text(block, encoding="utf-8", newline="\n")
        flag = top / "github_env"
        flag.write_text("", encoding="utf-8")
        env = {name: value for name, value in os.environ.items()
               if name not in ("GENERATE_EXIT", "CHECK_EXIT", "RUNLOG_EXIT", "GITHUB_ENV")}
        env.update({
            "PATH": str(stubs) + os.pathsep + os.environ.get("PATH", ""),
            "GITHUB_ENV": flag.as_posix(),
            "GENERATE_EXIT": str(generate),
            "CHECK_EXIT": str(check),
            "RUNLOG_EXIT": str(runlog),
        })
        # GitHub's default shell for run blocks: bash --noprofile --norc -eo pipefail {0}
        result = subprocess.run([BASH, "--noprofile", "--norc", "-eo", "pipefail", script.as_posix()],
                                cwd=repo, env=env, capture_output=True, text=True, encoding="utf-8",
                                errors="replace", check=False)
        return result, repo, flag.read_text(encoding="utf-8")

    def assert_previous_pages_back(self, result, repo, flag):
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertEqual((repo / "docs/index.html").read_text(encoding="utf-8"), "published", output)
        self.assertFalse((repo / "docs/providers/index.html").exists(), output)
        self.assertFalse((repo / "ics/new.ics").exists(), output)
        self.assertEqual(git(repo, "status", "--porcelain", "--", *RESTORED), "", output)
        self.assertIn("SITE_CHECK_FAILED=1", flag, output)

    def test_both_generator_steps_have_the_same_body(self):
        refresh, rebuild = (self.blocks[name] for name in GENERATOR_STEPS)
        for name in GENERATOR_STEPS:
            with self.subTest(step=name):
                self.assertIn("scripts/generate.py", self.blocks[name])
        self.assertEqual(refresh, rebuild)

    def test_a_healthy_build_is_left_for_the_commit_step(self):
        for name in GENERATOR_STEPS:
            with self.subTest(step=name):
                result, repo, flag = self.run_step(name)
                output = result.stdout + result.stderr
                self.assertEqual(result.returncode, 0, output)
                self.assertEqual((repo / "docs/index.html").read_text(encoding="utf-8"), "half-built", output)
                self.assertTrue((repo / "docs/providers/index.html").exists(), output)
                self.assertNotIn("SITE_CHECK_FAILED", flag, output)

    def test_a_failed_build_puts_the_previous_pages_back(self):
        for name in GENERATOR_STEPS:
            with self.subTest(step=name):
                self.assert_previous_pages_back(*self.run_step(name, generate=1))

    def test_a_failed_check_puts_the_previous_pages_back(self):
        for name in GENERATOR_STEPS:
            with self.subTest(step=name):
                self.assert_previous_pages_back(*self.run_step(name, check=1))

    def test_a_failed_build_is_still_held_back_when_the_stamp_cannot_be_written(self):
        for name in GENERATOR_STEPS:
            with self.subTest(step=name):
                result, repo, flag = self.run_step(name, generate=1, runlog=1)
                self.assert_previous_pages_back(result, repo, flag)
                self.assertIn("could not record the failed build", result.stdout + result.stderr)

    def test_one_path_that_cannot_be_restored_does_not_stop_the_others(self):
        def untrack_archive(repo):
            git(repo, "rm", "-q", "--cached", "data/archive.csv")
            git(repo, "commit", "-q", "-m", "archive no longer tracked")

        for name in GENERATOR_STEPS:
            with self.subTest(step=name):
                result, repo, flag = self.run_step(name, generate=1, prepare=untrack_archive)
                output = result.stdout + result.stderr
                self.assertEqual(result.returncode, 0, output)
                self.assertEqual((repo / "docs/index.html").read_text(encoding="utf-8"), "published", output)
                self.assertIn("SITE_CHECK_FAILED=1", flag, output)
                self.assertIn("could not restore data/archive.csv", output)


if __name__ == "__main__":
    unittest.main()
