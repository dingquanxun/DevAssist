"""Production evidence + local Git + recorded GitLab API responses, no external requests."""
import json
from unittest.mock import patch
from urllib.error import HTTPError

from tests.test_git_delivery import GitLabCheckout, PROJECT
from tests.test_merge_check import TEST, git
from yunxiao_core import desktop_auth, gitlab_context, release_mr, service_http

PROD = "prod-20261217"


class ReleaseMRTests(GitLabCheckout):
    def setUp(self):
        super().setUp()
        git(self.server, "branch", "master", self.base)
        git(self.server, "branch", PROD, self.test)
        self.evidence = self.root / "verified.json"
        self.build = {"environment": "production", "number": 87, "commit": self.test, "result": "SUCCESS",
                      "deployment": "success", "verified": True, "url": "https://ci.example.test/job/app/87"}
        self.evidence.write_text(json.dumps([self.build]))
        self.apply = ("--apply", self.test, self.base)
        self.mr = {"iid": 19, "source_project_id": 5, "target_project_id": 5, "state": "opened",
                   "source_branch": PROD, "target_branch": "master", "sha": self.test, "draft": True}
        self.token = "synthetic-secret-value"
        self.account = {"host": "git.example.test", "token": self.token}
        for obj, attr, value in [(desktop_auth, "configured", True), (desktop_auth, "read_service", self.account),
                                 (service_http, "build_opener", None)]:
            p = patch.object(obj, attr)
            mock = p.start()
            self.addCleanup(p.stop)
            if value is not None:
                mock.return_value = value
            else:
                self.http = mock.return_value.open

    def responses(self, *values):
        def respond(request, timeout):
            response = self.http.return_value
            value = values[self.http.call_count - 1]
            if isinstance(value, Exception):
                raise value
            response.__enter__.return_value.headers = {}
            response.__enter__.return_value.read.return_value = json.dumps(value).encode()
            return response

        self.http.reset_mock()
        self.http.side_effect = respond

    def run_mr(self, *args, production=PROD, success=True):
        result = self.invoke("release-mr", "--production", production, "--evidence", str(self.evidence),
                             *args, success=success)
        self.assertNotIn(self.token, str(result))
        return result

    def methods(self):
        return [c.args[0].get_method() for c in self.http.call_args_list]

    def test_preview_create_readback_and_no_duplicate_or_direct_trunk_push(self):
        before = git(self.server, "show-ref")
        self.responses([])
        preview = self.run_mr()
        self.assertEqual(preview["status"], "ready")
        self.assertEqual(self.methods(), ["GET"])
        self.responses([{**self.mr, "source_project_id": 99}], {"iid": 19}, self.mr)
        created = self.run_mr("--apply", preview["sourceSha"], preview["targetSha"])
        self.assertEqual(created["status"], "created")
        self.assertEqual(created["url"], "https://git.example.test/team/app/-/merge_requests/19")
        self.assertEqual(self.methods(), ["GET", "POST", "GET"])
        request = self.http.call_args_list[1].args[0]
        self.assertEqual(request.full_url, "https://git.example.test/api/v4/projects/team%2Fapp/merge_requests")
        self.assertNotIn(self.token, request.full_url)
        self.assertNotIn(self.token.encode(), request.data)
        self.assertIn(self.token, request.unredirected_hdrs.values())
        body = json.loads(request.data)
        self.assertEqual((body["source_branch"], body["target_branch"]), (PROD, "master"))
        self.assertTrue(body["title"].startswith("Draft: "))
        self.assertIn(self.test, body["description"])
        self.responses([self.mr], self.mr)
        self.assertEqual(self.run_mr(*self.apply)["status"], "existing")
        self.assertEqual(self.methods(), ["GET", "GET"])
        self.assertEqual(git(self.server, "show-ref"), before)

    def test_latest_prod_attempt_must_match_the_exact_verified_commit(self):
        for change in ({"deployment": "unknown", "verified": False}, {"verified": False},
                       {"deployment": "failed", "verified": False}, {"result": "FAILURE"},
                       {"commit": self.base}, {"commit": self.test[:8]}):
            with self.subTest(change=change):
                latest = {**self.build, "number": 88, **change}
                self.evidence.write_text(json.dumps([self.build, latest]))
                self.run_mr(*self.apply, success=False)
        self.evidence.write_text(json.dumps([{**self.build, "environment": "UAT"}]))
        self.run_mr(*self.apply, success=False)
        self.http.assert_not_called()

    def test_changed_heads_or_wrong_branch_are_rejected_before_api(self):
        self.run_mr(*self.apply, production=TEST, success=False)
        self.run_mr("--apply", self.test, self.feat, success=False)
        git(self.server, "branch", "-f", PROD, self.feat)
        self.run_mr(*self.apply, success=False)
        self.run_mr(success=False)
        self.http.assert_not_called()

    def test_review_completed_is_confirmed_by_ancestry(self):
        git(self.server, "branch", "-f", "master", self.test)
        self.assertEqual(self.run_mr()["status"], "already_merged")
        self.http.assert_not_called()

    def test_wrong_project_host_read_only_token_redirect_and_uncertain_write(self):
        self.account["host"] = "another.example.test"
        self.run_mr(*self.apply, success=False)
        self.http.assert_not_called()
        self.account["host"] = "git.example.test"
        for failure in [HTTPError("", 403, self.token, {}, None), HTTPError("", 302, self.token, {}, None),
                        TimeoutError(self.token), {"echo": self.token}]:
            self.responses([], failure)
            self.run_mr(*self.apply, success=False)
            self.assertEqual(self.methods(), ["GET", "POST"])

    def test_existing_mr_readback_must_match_project_branch_and_commit(self):
        for rows in ([{"iid": 10}], [self.mr, {**self.mr, "iid": 20}]):
            self.responses(rows)
            self.run_mr(*self.apply, success=False)
            self.assertEqual(self.methods(), ["GET"])
        for change in ({"sha": self.feat}, {"source_project_id": 8}, {"target_branch": "main"},
                       {"state": "merged"}, {"iid": 42}):
            self.responses([self.mr], {**self.mr, **change})
            self.run_mr(*self.apply, success=False)
            self.assertEqual(self.methods(), ["GET", "GET"])

    def test_source_changed_during_lookup_does_not_create(self):
        def moved(*args, **kwargs):
            git(self.server, "branch", "-f", PROD, self.feat)
            return []

        with patch.object(release_mr, "gitlab_get", side_effect=moved):
            self.run_mr(*self.apply, success=False)
        self.http.assert_not_called()

    def test_glab_uses_only_explicit_project_when_no_desktop_account(self):
        with patch.object(desktop_auth, "configured", return_value=False), \
                patch("shutil.which", return_value="/usr/bin/glab"), \
                patch.object(gitlab_context, "cli_json", return_value=self.mr) as cli:
            gitlab_context.create_release_mr(PROJECT, PROD, "master", self.test)
        command = cli.call_args.args[0]
        self.assertIn("POST", command)
        self.assertIn("git.example.test", command)
        self.assertIn("projects/team%2Fapp/merge_requests", command)
        self.assertIn("source_branch=" + PROD, command)
        self.assertNotIn("merge", command)
        self.http.assert_not_called()
