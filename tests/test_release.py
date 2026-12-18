from __future__ import annotations

import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass
from pathlib import Path
from unittest import mock

from yunxiao_core.gitlab_evidence import collect_history, workitem_merges
from yunxiao_core.release import contains, main, report


@dataclass(frozen=True)
class FakeCommit:
    id: str
    parents: tuple[str, ...]
    message: str


def _git(repo: Path, *args: str) -> str:
    env = os.environ.copy()
    env.update(
        {
            "GIT_AUTHOR_NAME": "Tester",
            "GIT_AUTHOR_EMAIL": "tester@example.com",
            "GIT_COMMITTER_NAME": "Tester",
            "GIT_COMMITTER_EMAIL": "tester@example.com",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
        }
    )
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        stdin=subprocess.DEVNULL, capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    return proc.stdout.strip()


def _make_commit(repo: Path, tree: str, parents: list[str], message: str) -> str:
    args = ["commit-tree", tree]
    for parent in parents:
        args.extend(["-p", parent])
    args.extend(["-m", message])
    return _git(repo, *args)


class ReleaseTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self._tmp.name)
        _git(self.repo, "init", "--quiet")
        empty_tree = _git(self.repo, "mktree")
        self.c_base = _make_commit(self.repo, empty_tree, [], "base")
        self.c_fix = _make_commit(self.repo, empty_tree, [self.c_base], "fix bug")
        self.c_new = _make_commit(self.repo, empty_tree, [self.c_fix], "after fix")
        self.c_other = _make_commit(self.repo, empty_tree, [self.c_base], "other branch")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_contains_ancestry_and_short_sha(self) -> None:
        self.assertIs(contains(self.repo, self.c_fix[:7], self.c_new[:7]), True)
        self.assertIs(contains(self.repo, self.c_fix, self.c_base), False)
        self.assertIs(contains(self.repo, self.c_fix, self.c_other), False)
        self.assertIsNone(contains(self.repo, "deadbeef", self.c_new))
        with self.assertRaises(ValueError):
            contains(self.repo, "HEAD", self.c_new)

    def test_contains_shallow_cannot_negate(self) -> None:
        with mock.patch("yunxiao_core.release._is_shallow", return_value=True):
            self.assertIs(contains(self.repo, self.c_fix, self.c_new), True)
            self.assertIsNone(contains(self.repo, self.c_fix, self.c_base))

    def test_report_old_verified_failed_retry_and_unverified(self) -> None:
        builds = [
            {
                "environment": "prod",
                "number": 1,
                "commit": self.c_base,
                "result": "success",
                "deployment": "success",
                "verified": True,
                "url": "https://ci/1",
                "verificationUrl": "https://verify/1",
            },
            {
                "environment": "prod",
                "number": 2,
                "commit": self.c_fix,
                "result": "success",
                "deployment": "failed",
                "verified": False,
                "url": "https://ci/2",
            },
            {
                "environment": "staging",
                "number": 1,
                "commit": self.c_base,
                "result": "success",
                "deployment": "success",
                "verified": True,
                "url": "https://ci/s1",
            },
            {
                "environment": "staging",
                "number": 2,
                "commit": self.c_fix,
                "result": "success",
                "deployment": "success",
                "verified": False,
                "url": "https://ci/s2",
            },
            {
                "environment": "canary",
                "number": 1,
                "commit": self.c_fix,
                "result": "success",
                "deployment": "failed",
                "verified": False,
                "url": "https://ci/c1",
            },
            {
                "environment": "canary",
                "number": 2,
                "commit": self.c_fix,
                "result": "success",
                "deployment": "success",
                "verified": True,
                "url": "https://ci/c2",
            },
            {
                "environment": "qa",
                "number": 1,
                "commit": self.c_fix,
                "result": "success",
                "deployment": "unknown",
                "verified": False,
                "url": "https://ci/q1",
            },
        ]
        res = report(self.repo, self.c_fix, builds)
        envs = res["environments"]

        self.assertEqual(envs["prod"]["status"], "not_released")
        self.assertEqual(envs["prod"]["latestAttempt"]["number"], 2)
        self.assertEqual(envs["prod"]["latestSuccessfulDeployment"]["number"], 1)
        self.assertEqual(envs["prod"]["latestVerified"]["number"], 1)
        self.assertEqual(len(envs["prod"]["records"]), 2)

        self.assertEqual(envs["staging"]["status"], "unknown")
        self.assertEqual(envs["staging"]["latestSuccessfulDeployment"]["number"], 2)
        self.assertEqual(envs["staging"]["latestVerified"]["number"], 1)

        self.assertEqual(envs["canary"]["status"], "released")
        self.assertEqual(envs["canary"]["latestVerified"]["number"], 2)
        self.assertIs(envs["canary"]["latestVerified"]["containsFix"], True)

        self.assertEqual(envs["qa"]["status"], "unknown")
        self.assertIsNone(envs["qa"]["latestSuccessfulDeployment"])

    def test_build_or_image_push_without_deployment_stays_unknown(self):
        result = report(self.repo, self.c_fix, [{
            "environment": "prod", "number": 1, "commit": self.c_fix,
            "result": "SUCCESS", "url": "https://ci.example.org/1",
        }])["environments"]["prod"]
        self.assertTrue(result["latestAttempt"]["containsFix"])
        self.assertIsNone(result["latestSuccessfulDeployment"])
        self.assertEqual(result["status"], "unknown")

    def test_report_rejects_invalid_inputs(self) -> None:
        base_item = {
            "environment": "prod",
            "number": 1,
            "commit": self.c_fix,
            "result": "success",
            "deployment": "success",
            "verified": True,
            "url": "https://ci/1",
        }
        with self.assertRaises(ValueError):
            report(self.repo, self.c_fix, [{**base_item, "number": True}])
        with self.assertRaises(ValueError):
            report(self.repo, self.c_fix, [{**base_item, "verified": "true"}])
        with self.assertRaises(ValueError):
            report(self.repo, self.c_fix, [{**base_item, "extra": 1}])
        with self.assertRaises(ValueError):
            report(self.repo, self.c_fix, [base_item, base_item])

    def test_main_build_and_evidence_modes(self) -> None:
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(
                [
                    "--checkout",
                    str(self.repo),
                    "--fix",
                    self.c_fix,
                    "--build",
                    "prod",
                    self.c_new,
                ]
            )
        self.assertEqual(code, 0)
        data = json.loads(out.getvalue())
        self.assertIs(data["environments"]["prod"][0]["containsFix"], True)

        err_only = io.StringIO()
        with redirect_stderr(err_only):
            code_err = main(["--checkout", str(self.repo), "--fix", self.c_fix])
        self.assertEqual(code_err, 2)
        self.assertIn("错误", err_only.getvalue())


class HistoryTest(unittest.TestCase):
    def test_direct_merge_only_and_multiple_integrations(self) -> None:
        commits = [
            FakeCommit("m2", ("m1", "f2"), "Merge branch for PROJ-1"),
            FakeCommit("f2", ("c1",), "follow up PROJ-1 and PROJ-10"),
            FakeCommit("m1", ("c1", "f1"), "Merge PROJ-2"),
            FakeCommit("f1", ("c1",), "feat: PROJ-1 initial"),
            FakeCommit("c1", (), "chore: XPROJ-1 init"),
        ]
        res = collect_history("m2", commits, ["PROJ-1", "proj-2"])
        self.assertEqual(workitem_merges("m2", commits, ["proj-1"])["proj-1"]["matchedCommit"], "f1")
        self.assertEqual(workitem_merges("m2", commits, ["proj-1"], "latest")["proj-1"]["matchedCommit"], "f2")
        self.assertEqual(workitem_merges("m2", commits, ["proj-1"], "all")["proj-1"], res["proj-1"])
        self.assertEqual(
            res["proj-1"],
            [
                {
                    "integrationCommit": "m1",
                    "matchedCommit": "f1",
                    "matchedChange": True,
                },
                {
                    "integrationCommit": "m2",
                    "matchedCommit": "f2",
                    "matchedChange": True,
                },
                {
                    "integrationCommit": "m2",
                    "matchedCommit": "m2",
                    "matchedChange": False,
                },
            ],
        )
        self.assertEqual(
            res["proj-2"],
            [
                {
                    "integrationCommit": "m1",
                    "matchedCommit": "m1",
                    "matchedChange": False,
                }
            ],
        )


if __name__ == "__main__":
    unittest.main()
