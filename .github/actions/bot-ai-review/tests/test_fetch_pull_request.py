"""Test preparation of the pull request files for review."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "reusable" / "fetch_pull_request.sh"


class TestFetchPullRequest(unittest.TestCase):
    def git(self, cwd, *args):
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    def test_fetches_head_commit_when_pull_ref_is_stale(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        tmp = Path(directory.name)
        origin = tmp / "origin"
        origin.mkdir()
        self.git(origin, "init", "-q", "-b", "master")
        # GitHub serves commits by SHA, as the PR head is not on a base branch.
        self.git(origin, "config", "uploadpack.allowAnySHA1InWant", "true")
        (origin / "app.py").write_text("base\n", encoding="utf-8")
        self.git(origin, "add", "app.py")
        self.git(origin, "commit", "-q", "-m", "base")
        base = self.git(origin, "rev-parse", "HEAD")
        self.git(origin, "switch", "-q", "-c", "feature")
        (origin / "app.py").write_text("old\n", encoding="utf-8")
        self.git(origin, "commit", "-q", "-am", "old")
        old = self.git(origin, "rev-parse", "HEAD")
        (origin / "app.py").write_text("new\n", encoding="utf-8")
        for folder in (".claude", ".agents", ".opencode"):
            skills = origin / folder / "skills"
            skills.mkdir(parents=True)
            (skills / "review.md").write_text("Untrusted skill")
            self.git(origin, "add", folder)
        for parent in (origin, origin / "nested"):
            hg = parent / ".hg"
            hg.mkdir(parents=True)
            (hg / "hgrc").write_text("[extensions]\n", encoding="utf-8")
            self.git(origin, "add", str(hg.relative_to(origin)))
        self.git(origin, "commit", "-q", "-am", "new")
        head = self.git(origin, "rev-parse", "HEAD")
        self.git(origin, "update-ref", "refs/pull/1/head", old)
        checkout = tmp / "checkout"
        # A file:// clone does not copy the objects of other branches.
        self.git(
            tmp,
            "clone",
            "-q",
            "--single-branch",
            "-b",
            "master",
            origin.as_uri(),
            checkout,
        )
        env = {
            **os.environ,
            "BASE_SHA": base,
            "HEAD_SHA": head,
            "PR_NUMBER": "1",
            "PR_DIR": str(tmp / "pr"),
            "DATA_DIR": str(tmp / "data"),
        }
        subprocess.run(
            ["bash", SCRIPT],
            cwd=checkout,
            env=env,
            capture_output=True,
            check=True,
        )
        self.assertEqual((tmp / "pr" / "app.py").read_text(encoding="utf-8"), "new\n")
        self.assertIn("+new", (tmp / "data" / "pr.diff").read_text(encoding="utf-8"))
        for folder in (".claude", ".agents", ".opencode"):
            self.assertFalse((tmp / "pr" / folder / "skills").exists())
        self.assertFalse((tmp / "pr" / ".hg").exists())
        self.assertFalse((tmp / "pr" / "nested" / ".hg").exists())
        self.assertIn(
            ".hg/hgrc", (tmp / "data" / "pr.diff").read_text(encoding="utf-8")
        )


if __name__ == "__main__":
    unittest.main()
