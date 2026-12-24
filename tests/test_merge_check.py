"""Real Git histories with a local origin. No GitLab or cloud credentials are required."""

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from yunxiao_cli import main
from yunxiao_core import merge_check as mc


FEATURE = "feat/EX-7"
TEST = "test/iteration-1"


def git(path, *args):
    return subprocess.check_output(
        ["git", "-C", str(path), *args], text=True, stderr=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
    ).strip()


class GitHistory(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, {
            "GIT_AUTHOR_NAME": "Tester", "GIT_AUTHOR_EMAIL": "tester@example.org",
            "GIT_COMMITTER_NAME": "Tester", "GIT_COMMITTER_EMAIL": "tester@example.org",
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
        })
        env.start()
        self.addCleanup(env.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.server = self.root / "origin"
        self.client = self.root / "local checkout"
        self.server.mkdir()
        git(self.server, "init", "-q", "-b", "main")
        self.base = self.commit("main", "service.txt", "base")
        git(self.server, "branch", FEATURE)
        git(self.server, "branch", TEST)
        self.feat = self.commit(FEATURE, "功能 file.txt", "EX-7 add feature")
        self.test = self.commit(TEST, "test.txt", "other work")
        git(self.server, "checkout", "-q", "main")
        git(self.root, "clone", "-q", str(self.server), str(self.client))

    def commit(self, branch, filename, text, repo=None):
        repo = repo or self.server
        if git(repo, "branch", "--show-current") != branch:
            git(repo, "checkout", "-q", branch)
        (repo / filename).write_text(text + "\n", encoding="utf-8")
        git(repo, "add", "--", filename)
        git(repo, "commit", "-qm", text)
        return git(repo, "rev-parse", "HEAD")

    def sync(self, branch):
        git(self.server, "checkout", "-q", branch)
        git(self.server, "merge", "-q", "--no-edit", "main")
        return git(self.server, "rev-parse", "HEAD")


class MergeCheckTests(GitHistory):
    def check(self, expected, **kwargs):
        options = {"checkout": self.client, "test": TEST, "feature": FEATURE, **kwargs}
        data = mc.check_merge(**options)
        self.assertEqual(data["status"], expected, data)
        self.assertEqual(data["ok"], expected == "ready", data)
        return data

    def cli(self, *options):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["merge-check", "--checkout", str(self.client), "--test", TEST, *options])
        return code, json.loads(buf.getvalue())

    def test_cli_current_feature_includes_three_verified_heads_and_clean_tree(self):
        git(self.client, "checkout", "-q", FEATURE)
        code, data = self.cli()
        self.assertEqual(code, 0, data)
        self.assertEqual(data["behindMain"], {"feature": 0, "test": 0})
        self.assertEqual(data["heads"], {
            "main": {"branch": "main", "sha": self.base},
            "feature": {"branch": FEATURE, "sha": self.feat},
            "test": {"branch": TEST, "sha": self.test},
        })
        self.assertEqual(data["merge"]["files"], ["功能 file.txt"])
        self.assertFalse(data["merge"]["conflict"])
        self.assertEqual(data["incoming"]["commits"], [{"sha": self.feat, "subject": "EX-7 add feature"}])
        self.assertEqual(data["extraMain"]["count"], 0)

    def test_both_behind_live_origin_even_if_tracking_refs_stale_and_checkout_dirty(self):
        fix1 = self.commit("main", "fix 1", "hotfix 1")
        fix2 = self.commit("main", "fix 2", "hotfix 2")
        (self.client / "service.txt").write_text("staged")
        git(self.client, "add", "service.txt")
        (self.client / "service.txt").write_text("dirty")
        (self.client / "new file").write_text("untracked")

        def snapshot():
            return (git(self.client, "show-ref"), git(self.server, "show-ref"),
                    git(self.client, "symbolic-ref", "HEAD"), git(self.client, "diff"),
                    git(self.client, "diff", "--cached"), (self.client / "new file").read_text(),
                    sorted(str(p) for p in (self.client / ".git/objects").rglob("*")),
                    (self.client / ".git/FETCH_HEAD").exists())

        before = snapshot()
        code, data = self.cli("--feature", FEATURE)
        self.assertEqual(code, 1)
        self.assertEqual(data["status"], "blocked", data)
        self.assertEqual(data["behindBaseline"], {"feature": 2, "test": 2})
        self.assertEqual(data["heads"]["main"]["sha"], fix2)
        self.assertFalse(data["baselineMerge"]["conflict"])
        for evidence in data["missingMain"].values():
            self.assertEqual(evidence["files"], ["fix 1", "fix 2"])
            self.assertEqual([row["sha"] for row in evidence["commits"]], [fix2, fix1])
        self.assertEqual(before, snapshot())

    def test_feature_only_behind_allows_integration_test_without_forced_sync(self):
        self.commit("main", "fix", "hotfix")
        synced = self.sync(TEST)
        data = self.check("ready")
        self.assertEqual(data["heads"]["test"]["sha"], synced)
        self.assertEqual(data["behindMain"], {"feature": 1, "test": 0})
        self.assertIn("集成测试", data["message"])
        self.assertEqual(data["merge"]["files"], ["功能 file.txt"])
        self.assertEqual(data["extraMain"]["count"], 0)

    def test_test_only_behind_reports_exact_intersection_for_review(self):
        fix = self.commit("main", "fix", "hotfix")
        self.sync(FEATURE)
        data = self.check("review")
        self.assertEqual(data["behindMain"], {"feature": 0, "test": 1})
        self.assertEqual(data["extraMain"]["commits"], [{"sha": fix, "subject": "hotfix"}])
        self.assertEqual(data["extraMain"]["files"], ["fix"])
        self.assertEqual(data["incoming"]["count"], 3)
        self.assertEqual(data["merge"]["files"], ["fix", "功能 file.txt"])

    def test_partially_shared_main_does_not_count_unrelated_tips(self):
        first = self.commit("main", "one", "first")
        self.sync(FEATURE)
        self.commit("main", "two", "second")
        data = self.check("blocked")
        self.assertEqual(data["behindMain"], {"feature": 1, "test": 2})
        self.assertEqual([row["sha"] for row in data["extraMain"]["commits"]], [first])

    def test_pinned_base_tracks_main_without_forcing_excluded_commit(self):
        self.commit("main", "later", "not for this iteration")
        data = self.check("ready", baseline=self.base)
        self.assertEqual(data["behindMain"], {"feature": 1, "test": 1})
        self.assertEqual(data["behindBaseline"], {"feature": 0, "test": 0})
        self.assertEqual(data["beyondBaseline"]["count"], 0)
        self.assertTrue(data["baseline"]["pinned"])

    def test_pinned_base_still_stops_when_excluded_commits_would_enter_test(self):
        self.commit("main", "excluded", "excluded")
        self.sync(FEATURE)
        data = self.check("review", baseline=self.base)
        self.assertEqual(data["beyondBaseline"]["files"], ["excluded"])
        self.sync(TEST)
        self.check("review", baseline=self.base)

    def test_pinned_base_must_be_full_main_ancestor(self):
        for value in (self.feat, self.base[:8], "HEAD~1", "0" * len(self.base), ""):
            with self.subTest(value=value):
                self.check("unknown", baseline=value)

    def test_conflict_stops_merge_with_exact_path_and_no_worktree_change(self):
        self.commit(FEATURE, "service.txt", "feature version")
        self.commit(TEST, "service.txt", "test version")
        data = self.check("blocked")
        self.assertTrue(data["merge"]["conflict"])
        self.assertEqual(data["merge"]["conflictFiles"], ["service.txt"])
        self.assertEqual(git(self.client, "status", "--porcelain"), "")

    def test_sync_conflict_is_reported_independently(self):
        self.commit("main", "service.txt", "main version")
        self.commit(TEST, "service.txt", "test version")
        data = self.check("blocked")
        self.assertFalse(data["merge"]["conflict"])
        self.assertEqual(data["baselineMerge"]["conflictFiles"], ["service.txt"])

    def test_already_integrated_feature_is_not_merged_twice(self):
        git(self.server, "checkout", "-q", TEST)
        git(self.server, "merge", "-q", "--no-edit", FEATURE)
        self.assertEqual(self.check("already_merged")["incoming"]["count"], 0)

    def test_local_unpushed_feature_is_not_silently_ignored(self):
        self.commit(FEATURE, "local", "unpublished", repo=self.client)
        data = self.check("unknown")
        self.assertIn("本地功能分支", data["message"])

    def test_invalid_and_duplicate_branches_never_resolve_other_refs(self):
        for value in ("refs/heads/main", "main", TEST, "-h", "a..b", "x:refs/heads/main", "@{-1}"):
            with self.subTest(value=value):
                self.check("unknown", feature=value)
        git(self.server, "tag", "tag-only")
        self.check("unknown", test="tag-only")

    def test_custom_trunk_is_explicit_and_no_implicit_fallback(self):
        git(self.server, "branch", "-m", "main", "trunk")
        self.check("unknown")
        data = self.check("ready", main="trunk")
        self.assertEqual(data["heads"]["main"]["branch"], "trunk")

    def test_unrelated_history_cannot_pass(self):
        git(self.server, "checkout", "-q", "--orphan", "other")
        git(self.server, "commit", "-qm", "unrelated root")
        self.check("unknown", test="other")

    def test_origin_changed_during_simulation_invalidates_result(self):
        simulate = mc._simulate

        def race(*args):
            result = simulate(*args)
            self.commit(TEST, "late", "new test change")
            return result

        with mock.patch.object(mc, "_simulate", side_effect=race):
            data = self.check("unknown")
        self.assertIn("重新预检", data["message"])

    def test_shallow_checkout_resolves_full_history_in_temporary_repo(self):
        shallow = self.root / "shallow"
        git(self.root, "clone", "-q", "--depth=1", self.server.as_uri(), str(shallow))
        self.commit("main", "fix", "hotfix")
        data = self.check("blocked", checkout=shallow)
        self.assertEqual(data["behindMain"], {"feature": 1, "test": 1})
        self.assertEqual(git(shallow, "rev-parse", "--is-shallow-repository"), "true")

    def test_truncated_incoming_evidence_requires_review(self):
        self.commit(FEATURE, "other", "extra")
        with mock.patch.object(mc, "COMMIT_LIMIT", 1):
            data = self.check("review")
        self.assertEqual(data["incoming"]["count"], 2)
        self.assertTrue(data["incoming"]["truncated"])
        self.assertEqual(len(data["incoming"]["commits"]), 1)

    def test_full_mode_supplies_all_evidence_without_bypassing_baseline_checks(self):
        self.commit(FEATURE, "second", "extra")
        with mock.patch.object(mc, "COMMIT_LIMIT", 1), mock.patch.object(mc, "FILE_LIMIT", 1):
            self.assertTrue(self.check("review")["merge"]["filesTruncated"])
            code, data = self.cli("--feature", FEATURE, "--full")
            self.assertEqual(code, 0, data)
            self.assertEqual(len(data["incoming"]["commits"]), 2)
            self.assertFalse(data["incoming"]["truncated"])
            self.assertEqual(data["merge"]["files"], ["second", "功能 file.txt"])
            self.commit("main", "hotfix", "late")
            self.check("blocked", full=True)

    def test_project_mismatch_stops_before_network(self):
        with mock.patch.object(mc, "_remote_heads") as remote:
            self.check("unknown", project="wrong/repo")
            remote.assert_not_called()

    def test_remote_failure_never_uses_stale_origin_and_redacts_git_errors(self):
        git(self.client, "remote", "set-url", "origin", str(self.root / "private-secret"))
        data = self.check("unknown")
        self.assertNotIn("private-secret", json.dumps(data))

    def test_cli_masks_secrets_in_remote_commit_titles(self):
        self.commit(FEATURE, "new", "abc-secret")
        with mock.patch.dict(os.environ, {"GITLAB_TOKEN": "abc-secret"}):
            code, data = self.cli("--feature", FEATURE)
        self.assertEqual(code, 0, data)
        self.assertNotIn("abc-secret", json.dumps(data))
        self.assertIn("[redacted]", json.dumps(data))

    def test_merge_tree_failure_never_falls_back_to_guessing(self):
        run = mc._run

        def unsupported(repo, command, *args, **kwargs):
            if command == "merge-tree":
                return subprocess.CompletedProcess([], 129, "", "unsupported secret")
            return run(repo, command, *args, **kwargs)

        with mock.patch.object(mc, "_run", side_effect=unsupported):
            data = self.check("unknown")
        self.assertIn("merge-tree", data["message"])
        self.assertNotIn("secret", str(data))

    def test_git_timeout_blocks_with_private_error(self):
        with mock.patch.object(mc, "run_git", side_effect=subprocess.TimeoutExpired("secret", 30)):
            data = self.check("unknown")
        self.assertNotIn("secret", str(data))

    def test_agent_start_with_registered_target_runs_actual_preflight(self):
        from yunxiao_core import agent_task
        from yunxiao_core.settings import Settings

        item = {"id": "w", "serialNumber": "EX-7", "status": {"name": "进行中"}, "sprint": {"id": "s"}}
        sprint = {
            "id": "s", "status": "DOING",
            "description": "|应用|仓库|分支名|\n|---|---|---|\n"
                           f"|API|https://git.example.org/demo/api|{TEST}|\n",
        }
        graph = mock.Mock(warnings=[])
        graph.resolve_item.return_value = item
        graph.relation_ids.return_value = []
        argv = ["agent-start", "EX-7", "--app", "API", "--allow", "merge", "--no-track",
                "--merge-check", "API", str(self.client), FEATURE]

        def task(*extra):
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = main(argv + list(extra))
            return code, buf.getvalue()

        with mock.patch.object(agent_task, "WorkitemGraph", return_value=graph), \
                mock.patch.object(agent_task, "resolve_reference", return_value=("EX-7", "O", "P", None)), \
                mock.patch.object(agent_task, "resolve_sprint", return_value=sprint), \
                mock.patch("yunxiao_core.sprint_branches.settings", return_value=Settings("git.example.org")), \
                mock.patch.object(mc, "gitlab_remote_project", return_value="demo/api"):
            fix = self.commit("main", "fix", "late fix")
            code, output = task()
            self.assertEqual(code, 1, output)
            self.assertIn("blocked", output)
            self.assertIn("本次可执行操作　无", output)
            self.assertIn(fix, output)
            self.assertIn("late fix", output)
            self.assertIn("功能 file.txt", output)
            code, output = task("--baseline", "API", self.base)
            self.assertEqual(code, 0, output)
            self.assertIn("本次可执行操作　merge", output)
            self.assertIn("落后固定基线", output)
            self.assertIn("功能分支 0 个提交", output)
            self.assertIn("模拟结果树", output)

    def test_current_branch_switch_invalidates_inferred_feature(self):
        git(self.client, "checkout", "-q", FEATURE)
        simulate = mc._simulate

        def changed(*args):
            result = simulate(*args)
            git(self.client, "checkout", "-q", "main")
            return result

        with mock.patch.object(mc, "_simulate", side_effect=changed):
            self.check("unknown", feature=None)

    def test_inherited_git_environment_cannot_redirect_temporary_repo(self):
        before = git(self.server, "show-ref")
        with mock.patch.dict(os.environ, {"GIT_DIR": str(self.server / ".git"),
                                          "GIT_WORK_TREE": str(self.server)}):
            self.check("ready")
        self.assertEqual(before, git(self.server, "show-ref"))
