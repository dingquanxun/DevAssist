import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts import configure_token
from yunxiao_cli import main
from yunxiao_core import credential_store, desktop_auth as auth, doctor
from yunxiao_core.cli_io import cli_json
from yunxiao_core.projex_cli import get_workitem, projex_web_root


class DesktopAccountTest(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        home = stack.enter_context(tempfile.TemporaryDirectory())
        stack.enter_context(patch.object(Path, "home", return_value=Path(home)))
        stack.enter_context(patch.dict(os.environ, {}, clear=True))
        self.exe = str(Path(home) / "bin" / "aliyun")
        self.store = None

        def fake(action, data=None):
            if action == "read":
                if not self.store:
                    raise RuntimeError("locked")
                return self.store
            self.store = data

        self.vault = stack.enter_context(patch.object(auth, "credential", side_effect=fake))
        self.addCleanup(auth._read.cache_clear)
        self.account = {auth.TOKEN: "fake-private-token", auth.ORG: "org-a"}

    def test_devassist_reuses_the_original_desktop_account_without_writing_it(self):
        legacy = Path.home() / ".config" / "yunxiao-plugin" / "desktop.enabled"
        legacy.parent.mkdir(parents=True)
        legacy.touch()
        self.store = json.dumps(dict(self.account, cli=self.exe)).encode()
        self.assertEqual(credential_store.SERVICE, "com.github.dingquanxun.yunxiao-plugin")
        self.assertEqual(credential_store.ACCOUNT, "codex-desktop")
        command, env = auth.invocation(["aliyun", "devops", "base-get-user-by-token"])
        self.assertEqual(command[0], self.exe)
        self.assertEqual(env[auth.ORG], self.account[auth.ORG])
        self.assertEqual(env[auth.TOKEN], self.account[auth.TOKEN])
        self.vault.assert_called_once_with("read")

    def test_configure_once_then_fresh_process_uses_it(self):
        output = io.StringIO()
        with patch("sys.argv", ["configure_token.py", "--service", "yunxiao"]), patch("sys.stdin.isatty", return_value=True), \
                patch("shutil.which", return_value=self.exe), patch("getpass.getpass", return_value=self.account[auth.TOKEN]), \
                patch("subprocess.run", side_effect=[subprocess.CompletedProcess([], 0, b'[{"id":"org-a"}]'),
                                                     subprocess.CompletedProcess([], 0, b'{"id":"self"}')]) as run, \
                contextlib.redirect_stdout(output):
            configure_token.main()
        for call in run.call_args_list:
            self.assertNotIn(self.account[auth.TOKEN], str(call.args))
        self.assertNotIn(self.account[auth.TOKEN], output.getvalue())
        self.assertEqual(auth.marker().read_bytes(), b"")
        self.assertTrue(auth.configured())
        auth._read.cache_clear()
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, '{"id":"123"}', "")) as run:
            self.assertEqual(get_workitem("123", None)["id"], "123")
            self.assertEqual(run.call_args.args[0][0], self.exe)
            self.assertEqual(run.call_args.kwargs["env"], self.account)
        self.assertNotIn(auth.TOKEN, os.environ)

    def test_invalid_token_cannot_replace_previous_account(self):
        auth.save(self.account, self.exe)
        with patch("sys.argv", ["configure_token.py", "--service", "yunxiao"]), patch("sys.stdin.isatty", return_value=True), \
                patch("shutil.which", return_value=self.exe), patch("getpass.getpass", return_value="invalid"), \
                patch("subprocess.run", side_effect=OSError()), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()), \
                self.assertRaises(SystemExit) as error:
            configure_token.main()
        self.assertNotIn("invalid", str(error.exception))
        self.assertEqual(auth._read()[auth.TOKEN], self.account[auth.TOKEN])

    def test_no_secret_arguments_or_pipe(self):
        for tty, arguments in ((False, []), (True, ["do-not-echo-this"])):
            with patch("sys.stdin.isatty", return_value=tty), patch("sys.argv", ["setup", *arguments]), \
                    self.assertRaises(SystemExit) as error:
                configure_token.main()
            self.assertNotIn("do-not-echo-this", str(error.exception))
        self.vault.assert_not_called()

    def test_logout_rotation_and_legacy_environment(self):
        cmd = ["aliyun", "devops", "base-get-user-by-token"]
        os.environ.update({auth.TOKEN: "previous", auth.REGION: "https://different.invalid"})
        self.assertEqual(auth.invocation(cmd), (cmd, None))
        auth.save(self.account, self.exe)
        self.assertNotIn(auth.REGION, auth.invocation(cmd)[1])
        auth.save({auth.TOKEN: "rotated", auth.ORG: "new"}, self.exe)
        self.assertEqual(auth.invocation(cmd)[1][auth.TOKEN], "rotated")
        auth.clear()
        self.assertFalse(auth.configured())
        self.assertIsNone(self.store)
        self.assertEqual(auth.invocation(cmd), (cmd, None))

    def test_offline_doctor_and_unrelated_tools_never_fetch_secret(self):
        auth.save(self.account, self.exe)
        self.vault.reset_mock()
        self.assertEqual(doctor._yunxiao({}), "desktop_configured_unverified")
        for cmd in (["git", "status"], ["glab", "api", "user"], ["aliyun", "version"]):
            self.assertEqual(auth.invocation(cmd), (cmd, None))
        self.vault.assert_not_called()

    def test_region_is_bound_to_the_account(self):
        auth.save({auth.TOKEN: "region-test", auth.REGION: "https://region.example.com"}, self.exe)
        os.environ.update({auth.REGION: "https://other.example.com", auth.ORG: "wrong"})
        self.assertEqual(projex_web_root(), "https://region.example.com")
        env = auth.invocation(["aliyun", "devops", "base-get-user-by-token"])[1]
        self.assertEqual(env[auth.REGION], "https://region.example.com")
        self.assertNotIn(auth.ORG, env)

    def test_credentials_are_not_sent_to_another_endpoint_or_organization(self):
        auth.save(self.account, self.exe)
        for args in [["--endpoint=https://other.invalid"], ["--api-base-url", "https://another.invalid"],
                     ["--cli-dry-run"], ["--organization-id=other"], ["--log-level", "DEBUG"],
                     ["--yunxiao-access-token", "unsafe"]]:
            with self.subTest(args=args), patch("subprocess.run") as run, self.assertRaises(RuntimeError):
                cli_json(["aliyun", "devops", "base-get-user-by-token", *args], "test")
            run.assert_not_called()

    def test_unavailable_or_invalid_store_fails_closed(self):
        auth.save(self.account, self.exe)
        for value in (None, b'{}', b'not-json'):
            self.store = value
            with patch("subprocess.run") as run, self.assertRaises(RuntimeError):
                cli_json(["aliyun", "devops", "base-get-user-by-token"], "test")
            run.assert_not_called()

    def test_redaction_in_skill_output_and_error(self):
        auth.save(self.account, self.exe)
        secret = self.account[auth.TOKEN]
        for result in (subprocess.CompletedProcess([], 0, json.dumps({"data": secret}), ""),
                       subprocess.CompletedProcess([], 1, "", "unexpected " + secret)):
            output = io.StringIO()
            with patch("subprocess.run", return_value=result), contextlib.redirect_stdout(output), \
                    contextlib.redirect_stderr(output):
                self.assertEqual(main(["devops", "projex-get-workitem", "--id", "123"]), result.returncode)
            self.assertNotIn(secret, output.getvalue())
            self.assertIn("[redacted]", output.getvalue())


if __name__ == "__main__":
    unittest.main()
