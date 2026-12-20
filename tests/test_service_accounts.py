import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from scripts import configure_token
from yunxiao_cli import main
from yunxiao_core import credential_store, desktop_auth as auth, doctor, gitlab_api, service_http
from yunxiao_core.gitlab_context import collect_merge_requests, gitlab_get, verify_branch
from yunxiao_core.jenkins_build import JenkinsClient
from yunxiao_core.settings import settings
from yunxiao_core.sprint_query import jenkins_builds


class ServiceAccountTests(unittest.TestCase):
    host = "git.example.com"
    mr = "https://git.example.com/group/app/-/merge_requests/23"
    root = "https://ci.example.com/jenkins"
    job = root + "/job/web/"
    git_token = "synthetic-gitlab-key"
    ci_token = "synthetic-jenkins-key"

    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.home = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.object(Path, "home", return_value=self.home))
        stack.enter_context(patch.dict(os.environ, {}, clear=True))
        self.data = {}
        self.vault = stack.enter_context(patch.object(auth, "credential", side_effect=self.credential))
        for clear in (auth._read.cache_clear, settings.cache_clear):
            clear()
            stack.callback(clear)
        self.output = io.StringIO()
        for redirect in (contextlib.redirect_stdout, contextlib.redirect_stderr):
            stack.enter_context(redirect(self.output))

    def credential(self, action, data=b"", *, service="yunxiao"):
        if action == "write":
            self.data[service] = data
        elif action == "delete":
            self.data.pop(service, None)
        elif service in self.data:
            return self.data[service]
        else:
            raise RuntimeError("locked")

    def configure(self, args=(), inputs=(), tokens=()):
        with patch("sys.argv", ["configure_token.py", *args]), patch("sys.stdin.isatty", return_value=True), \
                patch("builtins.input", side_effect=inputs), patch("getpass.getpass", side_effect=tokens):
            configure_token.main()

    def store_both(self):
        auth.save_service("gitlab", {"host": self.host, "token": self.git_token})
        auth.save_service("jenkins", {"root": self.root, "token": self.ci_token, "user": "lin"})

    def test_one_wizard_keeps_existing_yunxiao_and_validates_other_accounts(self):
        auth.save({auth.ORG: "old-org", auth.TOKEN: "original"}, "/opt/bin/aliyun")
        original = self.data["yunxiao"]
        with patch("yunxiao_core.gitlab_api.get_json", return_value=({"id": 1}, None)) as git, \
                patch("yunxiao_core.jenkins_build.get_json",
                      return_value=({"authenticated": True, "name": "lin"}, None)) as ci:
            self.configure(inputs=["", self.host, self.root, "lin"], tokens=[self.git_token, self.ci_token])
        self.assertEqual(self.data["yunxiao"], original)
        self.assertEqual(git.call_args.args[0], "https://git.example.com/api/v4/user")
        self.assertIn("/jenkins/whoAmI/api/json?", ci.call_args.args[0])
        self.assertNotIn(self.git_token, str(ci.call_args))
        self.assertNotIn(self.ci_token, str(git.call_args))
        self.assertEqual(set(self.data), {"yunxiao", "gitlab", "jenkins"})
        self.assertEqual(settings().gitlab_host, self.host)
        self.assertEqual(os.environ.copy(), {})
        for token in (self.git_token, self.ci_token, "original"):
            self.assertNotIn(token, self.output.getvalue())
            for f in self.home.rglob("*"):
                if f.is_file():
                    self.assertNotIn(token.encode(), f.read_bytes())

    def test_wrong_jenkins_identity_or_anonymous_access_cannot_replace_account(self):
        self.store_both()
        before = dict(self.data)
        for payload in ({"authenticated": True, "name": "other"},
                        {"authenticated": False, "name": "lin"},
                        {"authenticated": True, "anonymous": True, "name": "lin"}, {}):
            with self.subTest(payload=payload), patch.object(JenkinsClient, "_read", return_value=payload), \
                    self.assertRaises(SystemExit):
                self.configure(["--service", "jenkins"], [self.root, "lin"], ["invalid-token"])
            self.assertEqual(self.data, before)
        self.assertNotIn("invalid-token", self.output.getvalue())

    def test_gitlab_failure_does_not_block_jenkins_or_overwrite_old_token(self):
        self.store_both()
        with patch.object(gitlab_api, "read", return_value={"id": False}), \
                patch.object(JenkinsClient, "_read", return_value={"authenticated": True, "name": "lin"}), \
                self.assertRaisesRegex(SystemExit, "gitlab"):
            self.configure(inputs=["2 3", "new.example.com", self.root, "lin"], tokens=["bad", "updated"])
        self.assertEqual(auth.read_service("gitlab")["token"], self.git_token)
        self.assertEqual(auth.gitlab_host(), self.host)
        self.assertEqual(auth.read_service("jenkins")["token"], "updated")

    def test_only_selected_account_is_removed(self):
        self.store_both()
        self.configure(["--clear", "--service", "gitlab"])
        self.assertFalse(auth.configured("gitlab"))
        self.assertTrue(auth.configured("jenkins"))
        self.assertEqual(list(self.data), ["jenkins"])
        self.assertEqual(settings().gitlab_host, "gitlab.com")

    def test_offline_commands_do_not_access_vault_or_network(self):
        self.store_both()
        self.vault.reset_mock()
        with patch.object(service_http, "build_opener") as opener:
            self.configure(["--status"])
            states = doctor._services({})
            self.assertEqual(main(["config"]), 0)
            self.assertEqual(states["jenkins"]["status"], "desktop_configured_unverified")
            self.assertEqual(states["gitlab"]["status"], "desktop_configured_unverified")
        self.vault.assert_not_called()
        opener.assert_not_called()

    def test_credential_backend_uses_independent_entries_and_preserves_legacy_key(self):
        with patch.object(credential_store, "_mac") as backend, patch("sys.platform", "darwin"):
            credential_store.credential("read")
            credential_store.credential("read", service="gitlab")
            credential_store.credential("read", service="jenkins")
        self.assertEqual([c.args[-1] for c in backend.call_args_list],
                         ["codex-desktop", "codex-desktop-gitlab", "codex-desktop-jenkins"])

    def test_team_config_change_does_not_redirect_stored_token(self):
        self.store_both()
        f = auth.marker().parent / "config.json"
        f.write_text('{"gitlabHost":"other.example.com","businessProject":"team"}')
        with patch.object(gitlab_api, "read") as get, self.assertRaisesRegex(RuntimeError, "不一致"):
            gitlab_get("user", "me")
        get.assert_not_called()
        with self.assertRaises(SystemExit):
            self.configure(["--service", "gitlab"], [self.host])
        self.assertIn("team", f.read_text())

    def test_jenkins_does_not_combine_credentials_or_follow_a_foreign_job(self):
        self.store_both()
        os.environ.update(JENKINS_URL="https://another.example.com", JENKINS_USER="other",
                          JENKINS_API_TOKEN="unused")
        with patch("yunxiao_core.jenkins_build.get_json",
                   return_value=({"number": 3, "result": "SUCCESS"}, None)) as get:
            self.assertEqual(main(["jenkins-build", "--job-url", self.job]), 0)
            self.assertEqual(json.loads(self.output.getvalue())["number"], 3)
            self.assertIn(self.root + "/job/web/lastBuild/api/json?", get.call_args.args[0])
            self.assertNotIn("unused", str(get.call_args))
            for url in ["https://another.example.com/job/web/", self.root + "/job/%2E%2E/",
                        "https://ci.example.com/job/web", "https://user@ci.example.com/jenkins/job/web"]:
                with self.assertRaises(ValueError):
                    JenkinsClient.from_environment().build(url)
            self.assertEqual(get.call_count, 1)

    def test_sprint_query_uses_local_job_map_without_any_jenkins_variables(self):
        self.store_both()
        config = auth.marker().parent / "config.json"
        config.write_text(json.dumps({"jenkinsJobs": {"Web": self.job}}))
        target = type("Target", (), {"application": "web", "project": "group/app", "branch": "test"})()
        with patch.object(JenkinsClient, "branch_build", return_value={"number": 27}) as get:
            warnings = []
            builds = jenkins_builds([target], [], warnings)
            self.assertEqual(builds[0]["number"], 27)
            self.assertFalse(warnings)
            get.assert_called_once_with(self.job, "group/app", "test")
            os.environ["JENKINS_JOBS"] = json.dumps({"web": self.job + "job/other"})
            jenkins_builds([target], [("Web", self.job + "job/override")], warnings)
            get.assert_called_with(self.job + "job/override", "group/app", "test")

    def test_gitlab_detail_list_diff_branch_and_workitem_without_glab_or_path(self):
        self.store_both()
        row = {"iid": 23, "state": "opened", "title": "DEV-27", "source_branch": "feat",
               "target_branch": "test", "web_url": self.mr}
        responses = [row, [{"new_path": "a"}], {"id": 7}, [row],
                     {"name": "feat", "commit": {"id": "a" * 40}}, [row]]
        with patch.object(gitlab_api, "get_json", side_effect=[(v, "") for v in responses]) as get, \
                patch("subprocess.run") as child:
            self.assertEqual(main(["gitlab-mr", "--url", self.mr, "--diff"]), 0)
            self.assertEqual(json.loads(self.output.getvalue())["diffs"][0]["new_path"], "a")
            self.assertEqual(main(["gitlab-mr", "--repo", "https://git.example.com/group/app",
                                   "--reviewer-me"]), 0)
            self.assertIn("reviewer_id=7", get.call_args.args[0])
            self.assertEqual(verify_branch("group/app", "feat").source, "gitlab_api")
            result = collect_merge_requests([{"id": "1", "serialNumber": "DEV-27"}], {}, True)
            self.assertEqual(result["merge_requests"][0]["url"], self.mr)
            self.assertEqual(main(["gitlab-mr", "--url", self.mr.replace(self.host, "unrelated.test")]), 1)
            child.assert_not_called()
            for call in get.call_args_list:
                self.assertTrue(call.args[0].startswith("https://" + self.host + "/api/v4/"))
                self.assertNotIn(self.git_token, call.args[0])
        self.assertNotIn(self.git_token, self.output.getvalue())

    def test_unavailable_vault_never_silently_switches_accounts(self):
        self.store_both()
        self.data.clear()
        os.environ.update(JENKINS_URL=self.root, JENKINS_USER="lin", JENKINS_TOKEN="legacy")
        with patch("subprocess.run") as child, self.assertRaisesRegex(RuntimeError, "locked"):
            gitlab_get("user", "me")
        child.assert_not_called()
        with self.assertRaisesRegex(RuntimeError, "locked"):
            JenkinsClient.from_environment()
        warnings = []
        target = type("Target", (), {"application": "web"})()
        self.assertEqual(jenkins_builds([target], [("web", self.job)], warnings), [])
        self.assertTrue(warnings)

    def test_existing_glab_and_jenkins_environment_remain_available(self):
        os.environ.update(JENKINS_URL=self.root, JENKINS_USERNAME="lin", JENKINS_TOKEN="legacy")
        self.assertEqual(JenkinsClient.from_environment().user, "lin")
        with patch("shutil.which", return_value="/usr/bin/glab"), patch("subprocess.run",
                   return_value=subprocess.CompletedProcess([], 0, '{"id":1}', "")) as run:
            self.assertEqual(gitlab_get("user", "me")["id"], 1)
            self.assertEqual(run.call_args.args[0][0], "glab")
        self.vault.assert_not_called()

    def test_gitlab_repository_query_rejects_non_repository_links_without_loading_token(self):
        self.store_both()
        self.vault.reset_mock()
        for link in (self.mr, "https://other.invalid/team/app", "https://git.example.com/team/../app",
                     "https://git.example.com/group/app?private_token=invalid"):
            self.assertEqual(main(["gitlab-mr", "--repo", link]), 1)
        self.vault.assert_not_called()
        self.assertNotIn("private_token", self.output.getvalue())

    def test_gitlab_pagination_keeps_filters_and_uses_the_same_host(self):
        with patch.object(gitlab_api, "get_json", side_effect=[([{"id": 1}], "2"), ([{"id": 2}], "")]) as get:
            rows = gitlab_api.read(self.host, self.git_token, "merge_requests?state=opened", paginate=True)
            self.assertEqual(rows, [{"id": 1}, {"id": 2}])
            for n, call in enumerate(get.call_args_list, 1):
                self.assertEqual(call.args[0],
                                 f"https://{self.host}/api/v4/merge_requests?state=opened&page={n}&per_page=100")

    def test_token_input_requires_a_private_terminal_and_disallows_inline_values(self):
        for args in (["--service", "gitlab", self.git_token], ["--service", self.git_token],
                     ["--service", "jenkins", "--token", self.ci_token]):
            with self.assertRaises(SystemExit) as error:
                self.configure(args)
            self.assertNotIn(self.git_token, str(error.exception))
            self.assertNotIn(self.ci_token, str(error.exception))
        with patch("sys.stdin.isatty", return_value=False), \
                patch("sys.argv", ["setup", "--service", "gitlab"]), self.assertRaises(SystemExit):
            configure_token.main()
        self.vault.assert_not_called()

    def test_redirects_untrusted_pagination_and_reflected_tokens_fail_closed(self):
        self.assertIsNone(service_http.DirectRequests().redirect_request(None, None, 302, "", {}, "https://elsewhere"))
        with patch.object(service_http, "build_opener") as opener:
            response = opener.return_value.open.return_value.__enter__.return_value
            response.read.return_value = json.dumps({"echo": self.git_token}).encode()
            with self.assertRaisesRegex(RuntimeError, "敏感"):
                gitlab_api.read(self.host, self.git_token, "user")
            opener.return_value.open.side_effect = HTTPError("https://invalid", 302, "redirect", {}, None)
            with self.assertRaisesRegex(RuntimeError, "302"):
                gitlab_api.read(self.host, self.git_token, "user")
        with patch.object(gitlab_api, "get_json", return_value=([], "https://elsewhere")) as get:
            with self.assertRaisesRegex(RuntimeError, "分页"):
                gitlab_api.read(self.host, self.git_token, "merge_requests", paginate=True)
            get.assert_called_once()

    def test_job_urls_and_malformed_hosts_refused_before_reading_a_token(self):
        for service, value in [("gitlab", "https://host.example.com/user"), ("gitlab", "user@host"),
                               ("jenkins", "http://ci.example.com"), ("jenkins", self.job)]:
            with self.subTest(service=service, value=value), self.assertRaises(SystemExit):
                self.configure(["--service", service], [value])
        self.vault.assert_not_called()
