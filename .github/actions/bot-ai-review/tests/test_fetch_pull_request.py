"""Test preparation of the pull request files for review."""

import os
import subprocess
import tempfile
import unittest

SCRIPT = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "reusable",
    "fetch_pull_request.sh",
)


class TestFetchPullRequest(unittest.TestCase):
    def git(self, cwd, *args):
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    def commit(self, content):
        with open(os.path.join(self.origin, "app.py"), "w", encoding="utf-8") as f:
            f.write(content)
        self.git(self.origin, "commit", "-q", "-am", content)
        return self.git(self.origin, "rev-parse", "HEAD")

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = directory.name
        self.origin = os.path.join(self.tmp, "origin")
        os.mkdir(self.origin)
        self.git(self.origin, "init", "-q", "-b", "master")
        # GitHub serves commits by SHA, as the PR head is not on a base branch.
        self.git(self.origin, "config", "uploadpack.allowAnySHA1InWant", "true")
        with open(os.path.join(self.origin, "app.py"), "w", encoding="utf-8") as f:
            f.write("base\n")
        self.git(self.origin, "add", "app.py")
        self.git(self.origin, "commit", "-q", "-m", "base")
        self.base = self.git(self.origin, "rev-parse", "HEAD")
        self.git(self.origin, "switch", "-q", "-c", "feature")
        old = self.commit("old\n")
        self.head = self.commit("new\n")
        self.git(self.origin, "update-ref", "refs/pull/1/head", old)
        self.checkout = os.path.join(self.tmp, "checkout")
        # A file:// clone does not copy the objects of other branches.
        self.git(
            self.tmp,
            "clone",
            "-q",
            "--single-branch",
            "-b",
            "master",
            f"file://{self.origin}",
            self.checkout,
        )

    def test_fetches_head_commit_when_pull_ref_is_stale(self):
        env = {
            **os.environ,
            "BASE_SHA": self.base,
            "HEAD_SHA": self.head,
            "PR_DIR": os.path.join(self.tmp, "pr"),
            "DATA_DIR": os.path.join(self.tmp, "data"),
        }
        subprocess.run(
            ["bash", SCRIPT],
            cwd=self.checkout,
            env=env,
            capture_output=True,
            check=True,
        )
        with open(os.path.join(self.tmp, "pr", "app.py"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "new\n")
        with open(os.path.join(self.tmp, "data", "pr.diff"), encoding="utf-8") as f:
            self.assertIn("+new", f.read())


if __name__ == "__main__":
    unittest.main()
