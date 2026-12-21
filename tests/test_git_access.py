from contextlib import redirect_stdout
import io
import json
import os
import subprocess
import unittest
from unittest.mock import patch

from scripts import install
from tests.test_git_delivery import GitLabCheckout
from tests.test_merge_check import git
from yunxiao_core import git_access
from yunxiao_core.settings import Settings


HOST = "git.example.test"


def result(out="", error="", code=0):
    return subprocess.CompletedProcess([], code, out, error)


class AccessTests(GitLabCheckout):
    def test_existing_ssh_credential_is_used_without_importing_a_key(self):
        config = self.client / ".git/config"
        before = config.read_bytes()
        refs = git(self.server, "show-ref")
        with patch.object(git_access.desktop_auth, "read_service", side_effect=AssertionError), \
                redirect_stdout(io.StringIO()) as output:
            self.assertEqual(git_access.main(["--checkout", str(self.client)]), 0)
        report = json.loads(output.getvalue())
        self.assertEqual((report["protocol"], report["read"], report["push"]), ("ssh", "verified", "unverified"))
        self.assertTrue(report["commitIdentity"])
        self.assertEqual(config.read_bytes(), before)
        self.assertEqual(git(self.server, "show-ref"), refs)

    def test_checkout_specific_ssh_command_works_without_agent_environment(self):
        git(self.client, "config", "core.sshCommand", os.environ.pop("GIT_SSH_COMMAND"))
        self.assertTrue(git_access.inspect_checkout(self.client)["ok"])

    def test_untrusted_and_inline_password_origins_do_not_connect(self):
        for url in ("https://elsewhere.test/team/app", "https://me:secret@git.example.test/team/app",
                    "ext::git secret", "file:///tmp/other"):
            git(self.client, "remote", "set-url", "origin", url)
            with patch.object(git_access, "run_git", wraps=git_access.run_git) as calls:
                report = git_access.inspect_checkout(self.client)
            self.assertFalse(report["ok"])
            self.assertNotIn("secret", str(report))
            self.assertFalse(any("ls-remote" in call.args for call in calls.call_args_list))

    def test_https_without_ssh_and_failure_guidance(self):
        url = "https://git.example.test/team/app.git"
        for failure, expected in [("", "HTTPS"), ("authentication failed", "凭据管理器"),
                                  ("could not resolve host", "VPN")]:
            results = [result(), result(), result(url), result(url), result("", failure, int(bool(failure)))]
            with patch.object(git_access, "run_git", side_effect=results), patch.object(git_access, "inspect_ssh") as ssh:
                report = git_access.inspect_checkout(self.client)
            self.assertEqual(report["ok"], not bool(failure))
            self.assertIn(expected, report["message"])
            ssh.assert_not_called()


class FirstInstallTests(unittest.TestCase):
    def setUp(self):
        for obj, name, value in ((git_access, "settings", Settings(HOST, explicit_gitlab_host=True)),
                                 (install, "dependencies", None), (install, "install", "0.12.0"),
                                 (install, "configured", False)):
            p = patch.object(obj, name, return_value=value)
            p.start()
            self.addCleanup(p.stop)

    def test_host_probe_only_uses_explicit_ssh_target_and_no_secrets(self):
        with patch.dict(os.environ, {"GITLAB_TOKEN": "secret"}), patch("subprocess.run", return_value=result(
                "Welcome to GitLab, @mock-user!")) as run, redirect_stdout(io.StringIO()) as output:
            self.assertEqual(install.main([]), 0)
            run.assert_not_called()
            self.assertEqual(install.main(["--gitlab-host", HOST]), 0)
        args, kwargs = run.call_args
        self.assertIn("StrictHostKeyChecking=yes", args[0])
        self.assertIn("BatchMode=yes", args[0])
        self.assertEqual(args[0][-1], "git@" + HOST)
        self.assertNotIn("GITLAB_TOKEN", kwargs["env"])
        self.assertNotIn("mock-user", output.getvalue())
        self.assertIn("未验证具体仓库", output.getvalue())
        run.assert_called_once()

    def test_without_checkout_use_only_a_configured_host_never_guess_public_gitlab(self):
        with patch("subprocess.run", return_value=result("Welcome to GitLab, @tester!")) as run, \
                redirect_stdout(io.StringIO()):
            self.assertEqual(install.main(["--check", "--check-ssh"]), 0)
            self.assertEqual(run.call_args.args[0][-1], "git@" + HOST)
            with patch.object(git_access, "settings", return_value=Settings("gitlab.com")), \
                    patch.object(git_access.desktop_auth, "gitlab_host", return_value=""):
                self.assertEqual(install.main(["--check", "--check-ssh"]), 1)
            run.assert_called_once()

    def test_unconfigured_key_does_not_block_install_or_trigger_key_generation(self):
        error = result("", "Permission denied (publickey). mock-secret", 255)
        with patch("subprocess.run", return_value=error) as run, redirect_stdout(io.StringIO()) as output:
            self.assertEqual(install.main(["--gitlab-host", HOST]), 0)
            self.assertEqual(install.main(["--check", "--gitlab-host", HOST]), 1)
        self.assertIn("ssh-keygen", output.getvalue())
        self.assertIn(".pub", output.getvalue())
        self.assertNotIn("mock-secret", output.getvalue())
        self.assertEqual([call.args[0][0] for call in run.call_args_list], ["ssh", "ssh"])

    def test_unknown_fingerprint_and_bad_hosts_are_not_missing_keys(self):
        with patch("subprocess.run", return_value=result("", "Host key verification failed", 255)) as run:
            for host in ("-oProxyCommand=bad", "git@other", "https://example.test", "other.test"):
                self.assertFalse(git_access.inspect_ssh(host)["ok"])
            run.assert_not_called()
            message = git_access.inspect_ssh(HOST)["message"]
        self.assertIn("指纹", message)
        self.assertNotIn("ssh-keygen", message)
