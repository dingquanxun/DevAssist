import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import call, patch

from scripts import install, start_codex as start


class DependencyTests(unittest.TestCase):
    VERSIONS = {
        "git --version": "git version 2.38.0 (Apple Git)",
        "codex --version": "codex-cli 0.174.0",
        "aliyun version": "3.6.0",
        "aliyun devops version": "aliyun-cli-devops 0.9.2 (abcdef)",
    }

    def test_only_install_missing_and_recheck(self):
        versions = dict(self.VERSIONS)
        del versions["aliyun version"], versions["aliyun devops version"]
        actions = []

        def runner(cmd, *, probe=False, **kwargs):
            command = " ".join(cmd)
            if probe:
                return versions.get(command, "")
            actions.append(command)
            key = {"brew install aliyun-cli": "aliyun version",
                   "aliyun plugin install --names aliyun-cli-devops": "aliyun devops version"}[command]
            versions[key] = self.VERSIONS[key]

        with patch.object(install, "run", runner), patch("shutil.which", return_value="/bin/brew"), \
                redirect_stdout(io.StringIO()):
            install.dependencies(False, False)
            install.dependencies(False, False)
        self.assertEqual(actions, ["brew install aliyun-cli", "aliyun plugin install --names aliyun-cli-devops"])

    def test_check_never_installs_or_accepts_old_git(self):
        versions = dict(self.VERSIONS, **{"git --version": "git version 2.37.0"})
        with patch.object(install, "run", side_effect=lambda cmd, *, probe: versions.get(" ".join(cmd), "")):
            with self.assertRaisesRegex(RuntimeError, "git、glab"):
                install.dependencies(True, True)

    def test_unusable_after_install_is_an_error(self):
        with patch.object(install, "run", return_value=""), patch("shutil.which", return_value="brew"), \
                redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError, "aliyun-cli-devops"):
                install.dependencies(False, False)

    def test_install_does_not_forward_token_or_print_child_errors(self):
        sentinel = "mock-secret-never-print"
        proc = subprocess.CompletedProcess([], 1, sentinel.encode(), sentinel.encode())
        with patch.dict(os.environ, {start.TOKEN: sentinel, "GITLAB_TOKEN": sentinel}), \
                patch("subprocess.run", return_value=proc) as run:
            with self.assertRaises(RuntimeError) as error:
                install.run(["aliyun", "version"])
        self.assertNotIn(sentinel, str(error.exception))
        self.assertNotIn(start.TOKEN, run.call_args.kwargs["env"])
        self.assertNotIn("GITLAB_TOKEN", run.call_args.kwargs["env"])
        self.assertEqual(run.call_args.kwargs["stdin"], subprocess.DEVNULL)

    def test_missing_credentials_do_not_block_installation(self):
        output = io.StringIO()
        with patch.dict(os.environ, {}, clear=True), patch.object(install, "dependencies"), \
                patch.object(install, "configured", return_value=False), \
                patch.object(install, "install", return_value="1.0.0"), redirect_stdout(output):
            self.assertEqual(install.main([]), 0)
        self.assertIn("DevAssist 1.0.0 已启用", output.getvalue())
        self.assertIn("待配置", output.getvalue())
        self.assertIn("configure_token.py", output.getvalue())
        self.assertNotIn("start_codex.py", output.getvalue())


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.source = {"name": install.MARKET, "marketplaceSource": {
            "sourceType": "local", "source": str(install.ROOT)}}
        self.version = "0.11.0"
        self.plugin = {"pluginId": install.PLUGIN, "installed": True,
                       "enabled": True, "version": self.version}
        self.result = dict(self.plugin, installedPath="/actual")
        for context in (patch.object(install, "inspect_build", return_value={
                "version": self.version, "status": "valid"}), patch.object(install, "matches", return_value=True)):
            context.start()
            self.addCleanup(context.stop)

    def test_devassist_keeps_installed_plugin_and_skill_ids(self):
        market = json.loads((install.ROOT / ".claude-plugin/marketplace.json").read_text(encoding="utf-8"))
        plugin = json.loads((install.ROOT / "adapters/codex/plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(market["interface"]["displayName"], "DevAssist")
        self.assertEqual(plugin["extensions"]["com.openai"]["interface"]["displayName"], "DevAssist")
        self.assertEqual(plugin["name"], "yunxiao")
        self.assertEqual(market["plugins"][0]["name"], plugin["name"])
        self.assertEqual(market["name"], "yunxiao-local")
        self.assertEqual(install.PLUGIN, f'{plugin["name"]}@{market["name"]}')

    def test_devassist_icons_resolve_in_the_built_plugin(self):
        from adapters.codex.build import assemble

        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp)
            assemble(bundle)
            plugin = json.loads((bundle / "plugin.json").read_text(encoding="utf-8"))
            ui = plugin["extensions"]["com.openai"]["interface"]
            self.assertEqual(ui["websiteURL"], "https://github.com/dingquanxun/DevAssist")
            for field in ("logo", "composerIcon"):
                self.assertTrue(ui[field].startswith("./assets/"))
                self.assertTrue((bundle / ui[field]).read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))

    def test_first_use_builds_registers_and_verifies_actual_path(self):
        with patch.object(install, "plugin", side_effect=[
            {"marketplaces": []}, {}, {"marketplaces": [self.source]},
            {"installed": []}, self.result, {"installed": [self.plugin]},
        ]) as cli, patch("adapters.codex.build.build") as build:
            install.matches.side_effect = [False, True, True]
            self.assertEqual(install.install(False), self.version)
            build.assert_called_once_with()
            self.assertIn(call("marketplace", "add", "."), cli.call_args_list)
            self.assertIn(call("add", install.PLUGIN), cli.call_args_list)
            install.matches.assert_called_with(install.BUNDLE, Path("/actual"))

    def test_second_run_only_lists(self):
        with patch.object(install, "plugin", side_effect=[
            {"marketplaces": [self.source]}, {"installed": [self.plugin]},
        ]) as cli:
            self.assertEqual(install.install(False), self.version)
            self.assertEqual(cli.call_args_list, [call("marketplace", "list"),
                                                  call("list", "--marketplace", install.MARKET)])

    def test_conflicting_source_is_untouched(self):
        self.source["marketplaceSource"]["source"] = "/somewhere-else"
        with patch.object(install, "plugin", return_value={"marketplaces": [self.source]}) as cli:
            with self.assertRaisesRegex(RuntimeError, "同名"):
                install.install(False)
            cli.assert_called_once_with("marketplace", "list")

    def test_check_mode_skips_writes(self):
        with patch.object(install, "plugin", return_value={"marketplaces": []}) as cli, \
                patch("adapters.codex.build.build") as build:
            install.matches.return_value = False
            with self.assertRaisesRegex(RuntimeError, "本地构建"):
                install.install(True)
            build.assert_not_called()
            cli.assert_called_once_with("marketplace", "list")

    def test_disabled_or_corrupt_install_never_passes(self):
        for enabled in (False, True):
            with self.subTest(enabled=enabled), patch.object(install, "plugin", side_effect=[
                {"marketplaces": [self.source]}, {"installed": []}, self.result,
                {"installed": [dict(self.plugin, enabled=enabled)]},
            ]):
                install.matches.side_effect = [True, False]
                with self.assertRaisesRegex(RuntimeError, "启用状态|安装的文件"):
                    install.install(False)

    def test_invalid_prebuilt_bundle_stops_before_registration(self):
        with patch.object(install, "SOURCE", False), patch.object(install, "plugin",
                                                                  return_value={"marketplaces": []}) as cli:
            install.inspect_build.return_value = {"status": "modified"}
            with self.assertRaisesRegex(RuntimeError, "预构建包"):
                install.install(False)
            cli.assert_called_once_with("marketplace", "list")


class PrivateLauncherTests(unittest.TestCase):
    def test_only_token_needed_for_one_org(self):
        env = {}
        with patch("getpass.getpass", return_value="dummy"), \
                patch.object(start, "query", side_effect=[[{"id": "org-1"}], {"id": "me"}]) as query:
            start.connect(env)
            self.assertEqual(env, {start.TOKEN: "dummy", start.ORG: "org-1"})
            self.assertEqual([c.args[0] for c in query.call_args_list],
                             ["base-list-organizations", "base-get-user-by-token"])

    def test_no_guess_on_multiple_orgs(self):
        rows = [{"id": "one"}, {"id": "two"}]
        with patch("builtins.input", side_effect=["", "2"]), redirect_stdout(io.StringIO()):
            with self.assertRaises(RuntimeError):
                start.select_org(rows)
            self.assertEqual(start.select_org(rows), "two")

    def test_existing_org_skips_lookup(self):
        env = {start.TOKEN: "dummy", start.ORG: "mine"}
        with patch.object(start, "query", return_value={"id": "me"}) as query:
            start.connect(env)
            query.assert_called_once_with("base-get-user-by-token", env, "aliyun")

    def test_unconfirmed_region_sends_nothing(self):
        with patch.object(start, "query") as query, patch("builtins.input", return_value=""), \
                redirect_stdout(io.StringIO()):
            for url in ("http://example.org", "https://example.org"):
                with self.assertRaises(RuntimeError):
                    start.connect({start.REGION: url})
            query.assert_not_called()

    def test_token_is_not_passed_in_argv_or_printed(self):
        token = "secret-test-value"
        env = {start.TOKEN: token, start.ORG: "myorg"}
        output = io.StringIO()
        with patch.dict(os.environ, env, clear=True), patch("sys.argv", ["start_codex.py"]), \
                patch("sys.stdin.isatty", return_value=True), patch("os.execvpe") as launch, \
                patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, b'{"id":"ok"}')) as run, \
                redirect_stdout(output), redirect_stderr(output):
            start.main()
        self.assertNotIn(token, str(run.call_args.args))
        self.assertNotIn(token, output.getvalue())
        launch.assert_called_once_with("codex", ["codex"], env)

    def test_no_token_argument_or_piped_input(self):
        with patch("sys.stdin.isatty", return_value=False), patch.object(start, "connect") as connect:
            for argv in (["start_codex.py"], ["start_codex.py", "never-an-argument"]):
                with patch("sys.argv", argv), self.assertRaises(SystemExit):
                    start.main()
            connect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
