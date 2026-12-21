"""Real Git, with a temporary local repository behind a simulated SSH transport."""
from contextlib import redirect_stdout
import io
import json
import os
import shlex
import sys
from unittest import mock

from tests.test_merge_check import FEATURE, TEST, GitHistory, git
from yunxiao_cli import main
from yunxiao_core import desktop_auth, git_delivery as delivery
from yunxiao_core.settings import settings


PROJECT = "team/app"
ORIGIN = "git@git.example.test:team/app.git"


class GitLabCheckout(GitHistory):
    def setUp(self):
        super().setUp()
        settings.cache_clear()
        self.addCleanup(settings.cache_clear)
        config = self.root / "config.json"
        config.write_text('{"gitlabHost":"git.example.test"}')
        ssh = self.root / "ssh.py"
        ssh.write_text("""import os, sys
assert sys.argv[-2] == 'git@git.example.test'
cmd, path = sys.argv[-1].split(' ', 1)
assert cmd in ('git-upload-pack', 'git-receive-pack') and path == "'team/app.git'"
os.execvp(cmd, [cmd, os.environ['LOCAL_ORIGIN']])
""")
        os.environ.update(YUNXIAO_CONFIG_PATH=str(config), LOCAL_ORIGIN=str(self.server),
                          GIT_SSH_VARIANT="ssh", GIT_SSH_COMMAND=shlex.join([sys.executable, str(ssh)]))
        git(self.client, "remote", "set-url", "origin", ORIGIN)

    def invoke(self, command, *args, success=True):
        output = io.StringIO()
        with redirect_stdout(output):
            code = main([command, "--checkout", str(self.client), "--project", PROJECT, *args])
        result = json.loads(output.getvalue())
        self.assertEqual(code, 0 if success else 1, result)
        self.assertEqual(result["ok"], success)
        return result


class DeliveryTests(GitLabCheckout):
    def setUp(self):
        super().setUp()
        vault = mock.patch.object(desktop_auth, "read_service", side_effect=AssertionError("unexpected PAT"))
        vault.start()
        self.addCleanup(vault.stop)
        self.merge = ("--merge-test", self.feat, self.test, self.base)

    def deliver(self, *args, feature=FEATURE, test=TEST, success=True):
        return self.invoke("git-deliver", "--feature", feature, "--test=" + test, *args, success=success)

    def heads(self):
        return git(self.server, "show-ref")

    def test_local_commit_publish_preflight_merge_and_idempotent_replay(self):
        feature = "feat/DEV-27"
        git(self.client, "checkout", "-qb", feature)
        sha = self.commit(feature, "a.txt", "DEV-27", repo=self.client)
        git(self.client, "tag", "-a", "local-tag", "-m", "local tag")
        git(self.client, "config", "push.followTags", "true")
        git(self.client, "config", "push.pushOption", "merge_request.create")
        (self.client / "unrelated").write_text("my local work")
        git(self.client, "add", "unrelated")
        before = self.heads()
        snapshot = git(self.client, "status", "--porcelain")
        self.deliver(feature=feature, success=False)
        self.assertEqual(self.heads(), before)
        self.assertEqual(self.deliver("--push-feature", sha, feature=feature)["status"], "feature_pushed")
        self.assertEqual(self.deliver("--push-feature", sha, feature=feature)["status"], "up_to_date")
        self.assertNotIn("local-tag", self.heads())
        self.assertEqual(git(self.server, "rev-parse", feature), sha)
        self.assertEqual(git(self.server, "rev-parse", TEST), self.test)
        preflight = self.deliver(feature=feature)
        self.assertEqual(preflight["status"], "ready")
        args = ("--merge-test", sha, self.test, self.base)
        report = self.deliver(*args, feature=feature)
        self.assertEqual(report["status"], "test_pushed")
        self.assertEqual(git(self.server, "log", "-1", "--format=%H %P %T", TEST).split(),
                         [report["sha"], self.test, sha, preflight["merge"]["tree"]])
        self.assertEqual(self.deliver(*args, feature=feature)["status"], "already_merged")
        self.assertEqual(git(self.client, "branch", "--show-current"), feature)
        self.assertEqual(git(self.client, "status", "--porcelain"), snapshot)
        self.assertEqual(git(self.client, "worktree", "list", "--porcelain").count("worktree "), 1)
        self.assertEqual(git(self.server, "rev-parse", "main"), self.base)

    def test_publish_checks_current_ref_and_refuses_divergent_updates(self):
        before = self.heads()
        self.deliver("--push-feature", self.feat, success=False)
        sha = self.commit(FEATURE, "my.txt", "my change", self.client)
        self.deliver("--push-feature", self.feat, success=False)
        self.assertEqual(self.heads(), before)
        other = self.commit(FEATURE, "other", "teammate")
        self.deliver("--push-feature", sha, success=False)
        self.assertEqual(git(self.server, "rev-parse", FEATURE), other)

    def test_stale_preflight_missing_baseline_and_conflicts(self):
        self.deliver("--merge-test", self.feat, self.base, self.base, success=False)
        self.assertEqual(git(self.server, "rev-parse", TEST), self.test)
        fix = self.commit("main", "fix.txt", "late fix")
        before = self.heads()
        blocked = self.deliver("--merge-test", self.feat, self.test, fix, success=False)
        self.assertEqual(blocked["status"], "blocked")
        self.assertEqual(before, self.heads())
        self.sync(TEST)
        source = self.commit(FEATURE, "conflict", "left")
        target = self.commit(TEST, "conflict", "right")
        before = self.heads()
        report = self.deliver("--merge-test", source, target, fix, success=False)
        self.assertTrue(report["merge"]["conflict"])
        self.assertEqual(self.heads(), before)

    def test_wrong_target_or_multiple_push_urls_never_write_or_reveal_credentials(self):
        before = self.heads()
        for name in ("master", "main", "prod-20261217", "release/1", FEATURE, "-bad"):
            self.deliver(*self.merge, test=name, success=False)
        for name in ("master", "main", "production", TEST, "test-next"):
            self.deliver("--push-feature", self.feat, feature=name, success=False)
        secret = "synthetic-password"
        url = f"https://user:{secret}@elsewhere.test/team/app.git"
        git(self.client, "remote", "set-url", "--push", "origin", url)
        self.assertNotIn(secret, str(self.deliver(*self.merge, success=False)))
        git(self.client, "remote", "set-url", "--add", "--push", "origin", ORIGIN)
        self.assertNotIn(secret, str(self.deliver(*self.merge, success=False)))
        git(self.client, "remote", "set-url", "origin", "git@elsewhere.test:team/app.git")
        self.deliver(*self.merge, success=False)
        self.assertEqual(before, self.heads())

    def test_push_hook_is_honored_and_output_not_disclosed(self):
        hook = self.client / ".git/hooks/pre-push"
        hook.write_text("#!/bin/sh\necho synthetic-secret >&2\nexit 1\n")
        hook.chmod(0o755)
        before = self.heads()
        result = self.deliver(*self.merge, success=False)
        self.assertNotIn("synthetic-secret", str(result))
        self.assertEqual(self.heads(), before)
        self.assertEqual(git(self.client, "worktree", "list", "--porcelain").count("worktree "), 1)

    def test_recheck_detects_head_change_during_merge(self):
        push = delivery._push

        def move(*args):
            self.commit("main", "late", "new main")
            push(*args)

        with mock.patch.object(delivery, "_push", side_effect=move):
            report = self.deliver(*self.merge, success=False)
        self.assertIn("分支已变化", report["message"])
        self.assertEqual(git(self.server, "rev-parse", TEST), self.test)

    def test_unfetched_remote_commits_use_the_existing_checkout_ssh_command(self):
        git(self.client, "config", "core.sshCommand", os.environ.pop("GIT_SSH_COMMAND"))
        os.environ["GIT_SSH"] = "do-not-connect-to-network"
        target = self.commit(TEST, "new.txt", "new remote work")
        git(self.server, "checkout", "-q", "main")
        report = self.deliver("--merge-test", self.feat, target, self.base)
        self.assertEqual(report["parents"], [target, self.feat])
        self.assertEqual(git(self.server, "rev-parse", TEST), report["sha"])
