"""Release checks and real Git upgrades in isolated homes. No network or business credentials."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, redirect_stdout, redirect_stderr
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from hooks import update as hook
from scripts import install
from yunxiao_core import plugin_update as updates, plugin_upgrade as upgrade
from yunxiao_core.integrity import inspect_build

OLD = "a"*40
NEW = "b"*40
BASE = Path(__file__).resolve().parents[1]


def manifest(version):
    return json.dumps({"name": "devassist", "version": version})


class Home(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.tmp = Path(self.stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.home = self.tmp/"codex"
        self.home.mkdir()
        self.stack.enter_context(patch.dict(os.environ, CODEX_HOME=str(self.home)))

    def replace(self, obj, key, *args, **kwargs):
        return self.stack.enter_context(patch.object(obj, key, *args, **kwargs))


class Checks(Home):
    def setUp(self):
        super().setUp()
        self.cached = updates.cache()/"0.9.0"
        self.cached.mkdir(parents=True)
        (self.cached/"plugin.json").write_text(manifest("0.9.0"))
        (self.cached/"build-info.json").write_text(json.dumps({"sourceCommit": OLD, "version": "0.9.0"}))
        self.replace(updates, "ROOT", self.cached)
        self.replace(updates, "installed", return_value=(self.tmp, self.cached))
        self.tip = self.replace(updates, "tip", return_value=NEW)
        self.fetch = self.replace(updates, "_read_release", return_value=manifest("0.10.0"))
        self.apply = self.replace(upgrade, "upgrade")

    def test_async_prompt_hook_independent_of_usage_and_once_per_local_day(self):
        day = self.replace(updates, "date")
        day.today.return_value.isoformat.return_value = "2026-12-24"
        with patch.object(sys, "path", list(sys.path)), patch.object(sys, "stdin", io.StringIO("private")):
            response = hook.main()
            self.assertEqual(hook.main(), {})
            self.assertEqual(sys.stdin.tell(), 0)
            self.assertIn("0.10.0", response["systemMessage"])
            self.assertIn("确认", response["systemMessage"])
            self.assertEqual(response["hookSpecificOutput"]["hookEventName"], "UserPromptSubmit")
            self.assertNotIn("private", str(response))
            self.assertFalse((self.home/"devassist/usage.sqlite3").exists())
            self.tip.assert_called_once()
            self.fetch.assert_called_once_with(NEW, updates.MANIFEST, 5)
            day.today.return_value.isoformat.return_value = "2026-12-25"
            self.assertTrue(hook.main())
            self.assertEqual(self.tip.call_count, 2)
        self.apply.assert_not_called()

    def test_offline_failure_silent_across_windows_manual_retry_allowed(self):
        self.tip.side_effect = updates.UpdateError("network")
        with redirect_stderr(io.StringIO()) as err:
            updates.notify_on_use("workitem", [])
            updates.notify_on_use("agent-start", [])
        self.assertFalse(err.getvalue())
        self.tip.assert_called_once()
        self.tip.side_effect = None
        self.assertEqual(updates.execute("check")["status"], "available")
        self.assertEqual(self.tip.call_count, 2)
        self.apply.assert_not_called()

    def test_no_daily_network_for_offline_or_source_commands(self):
        for command in ("doctor", "config", "task-usage", "troubleshoot", "update"):
            updates.notify_on_use(command, [])
        updates.notify_on_use("workitem", ["--help"])
        with patch.object(updates, "ROOT", BASE):
            updates.notify_on_use("workitem", [])
        self.tip.assert_not_called()
        self.assertFalse((self.home/"devassist").exists())

    def test_concurrent_cli_fallback_only_one_reminder_never_on_stdout(self):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            with ThreadPoolExecutor(6) as pool:
                list(pool.map(lambda _: updates.notify_on_use("workitem", []), range(12)))
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(err.getvalue().count("0.10.0"), 1)
        self.tip.assert_called_once()
        self.apply.assert_not_called()

    def test_equal_older_and_invalid_versions_do_not_trigger_update(self):
        self.tip.return_value = OLD
        self.assertIsNone(updates.daily())
        self.fetch.assert_not_called()
        self.tip.return_value = NEW
        self.fetch.return_value = manifest("0.8.2")
        self.assertEqual(updates.execute("check")["status"], "ahead")
        self.fetch.return_value = manifest("0.9.0")
        self.assertEqual(updates.execute("check")["status"], "current")
        for data in (manifest("0.9.1\nmalicious"), manifest("0.9.1-beta"), '{"name":"other","version":"9.9.9"}'):
            self.fetch.return_value = data
            with self.assertRaises(updates.UpdateError):
                updates.execute("check")
        with self.assertRaises(updates.UpdateError):
            updates.execute("apply", NEW)
        self.apply.assert_not_called()

    def test_version_notes_filtered_and_preview_pinned(self):
        notes = "# Test\n## 0.10.0\nFix timeline\n## 0.9.0\nEarlier\n"
        self.fetch.side_effect = [manifest("0.10.0"), notes]
        out = updates.execute("changes")
        self.assertEqual(out["changes"], [{"version": "0.10.0", "notes": "Fix timeline"}])
        self.assertEqual(updates.execute("pending")["targetCommit"], NEW)
        self.assertEqual(self.tip.call_count, 1)
        for token in (None, "yes", NEW[:8], OLD):
            with self.assertRaises(updates.UpdateError):
                updates.execute("apply", token)
        self.apply.assert_not_called()
        self.assertEqual(updates.execute("apply", NEW)["status"], "upgraded")
        self.apply.assert_called_once_with(self.tmp, self.cached, NEW, "0.10.0")
        with self.assertRaises(updates.UpdateError):
            updates.execute("apply", NEW)
        self.apply.assert_called_once()

    def test_install_check_update_does_not_install_or_touch_account_settings(self):
        with patch.object(install, "install", side_effect=AssertionError), \
                patch.object(install, "dependencies", side_effect=AssertionError), \
                patch.object(install, "configured", side_effect=AssertionError), \
                redirect_stdout(io.StringIO()) as out:
            self.assertEqual(install.main(["--check-update"]), 0)
            self.apply.assert_not_called()
            self.assertEqual(json.loads(out.getvalue())["targetCommit"], NEW)
            self.assertEqual(install.main(["--update", NEW]), 0)
            self.apply.assert_called_once()

    def test_malformed_public_reference_or_manifest_not_trusted(self):
        with patch.object(updates, "git", side_effect=[updates.URL + ".git",
                                                      f"ref: refs/heads/other\tHEAD\n{NEW}\tHEAD"]):
            with self.assertRaises(updates.UpdateError):
                REAL_TIP()
        with patch.object(updates, "build_opener") as opener:
            with self.assertRaises(updates.UpdateError):
                REAL_READ("../other", updates.MANIFEST, 1)
            opener.assert_not_called()
            opener.return_value.open.return_value = io.BytesIO(b"!"*150000)
            with self.assertRaises(updates.UpdateError):
                REAL_READ(NEW, updates.MANIFEST, 1)

    def test_rewritten_remote_and_corrupt_local_state_do_not_install(self):
        with patch.object(updates, "git", return_value="ssh://example.org/unexpected") as git:
            with self.assertRaisesRegex(updates.UpdateError, "重写"):
                REAL_TIP()
            git.assert_called_once()
        updates.execute("check")
        (self.cached/"build-info.json").write_text(json.dumps({"version": "0.9.0", "sourceCommit": "c"*40}))
        with self.assertRaisesRegex(updates.UpdateError, "没有适用"):
            updates.execute("apply", NEW)
        self.apply.assert_not_called()

    def test_local_install_check_stays_offline(self):
        with patch.object(install, "dependencies"), patch.object(install, "configured", return_value=False), \
                patch.object(install, "install", return_value="0.16.0") as check, redirect_stdout(io.StringIO()):
            self.assertEqual(install.main(["--check"]), 0)
            check.assert_called_once_with(True)
        self.tip.assert_not_called()
        self.fetch.assert_not_called()
        self.apply.assert_not_called()


REAL_TIP = updates.tip
REAL_READ = updates._read_release


class Upgrades(Home):
    """Two real commits and a file:// origin. Only the Codex activation step is simulated."""

    def setUp(self):
        super().setUp()
        self.release = self.tmp/"release.git"
        self.root = self.tmp/"DevAssist checkout"
        self.release.mkdir()
        self.repo(self.release, "init", "--initial-branch", updates.BRANCH)
        self.repo(self.release, "config", "user.name", "Demo")
        self.repo(self.release, "config", "user.email", "demo@example.org")
        for folder in ("adapters/codex", "skills/update", "yunxiao_core", "hooks", "scripts"):
            (self.release/folder).mkdir(parents=True)
        (self.release/"yunxiao_cli.py").write_text('COMMANDS = {"update": None}\n')
        (self.release/".gitignore").write_text("/plugins/\n")
        (self.release/"hooks/hooks.json").write_text("{}")
        (self.release/"adapters/codex/assets").mkdir()
        (self.release/"adapters/codex/assets/icon.svg").touch()
        (self.release/"skills/yunxiao-workflow").mkdir()
        (self.release/"skills/yunxiao-workflow/SKILL.md").touch()
        (self.release/"skills/update/SKILL.md").write_text("# Example")
        shutil.copyfile(BASE/"adapters/codex/build.py", self.release/"adapters/codex/build.py")
        shutil.copyfile(BASE/"yunxiao_core/integrity.py", self.release/"yunxiao_core/integrity.py")
        (self.release/"yunxiao_core/__init__.py").touch()
        for name in ("install.py", "start_codex.py", "configure_token.py"):
            (self.release/"scripts"/name).touch()
        self.before = self.publish("1.0.0")
        self.repo(self.tmp, "clone", self.release.as_uri(), str(self.root))
        self.bundle = self.root/"plugins/devassist"
        self.broken = None
        self._install(self.root)
        self.after = self.publish("1.1.0")
        self.replace(updates, "URL", self.release.as_uri()[:-4])
        self.replace(upgrade, "URL", self.release.as_uri()[:-4])
        self.replace(updates, "_read_release", side_effect=lambda sha, path, timeout:
                     self.repo(self.release, "show", f"{sha}:{path}"))
        for module in (updates, upgrade):
            self.replace(module, "installed", side_effect=lambda: (self.root, self.cached))
        self.install = self.replace(upgrade, "_installer", side_effect=self._install)
        self.settings = self.home/"config.toml"
        self.settings.write_text("# unrelated local settings")
        self.preview = updates.execute("check")
        self.assertEqual(self.preview["targetCommit"], self.after)
        self.assertEqual(self.repo(self.root, "rev-parse", "HEAD"), self.before)
        self.install.assert_not_called()

    @staticmethod
    def repo(root, *args):
        return subprocess.check_output(["git", *args], cwd=root, stderr=subprocess.PIPE, text=True).strip()

    def publish(self, version):
        (self.release/updates.MANIFEST).write_text(manifest(version))
        self.repo(self.release, "add", ".")
        self.repo(self.release, "commit", "-m", version)
        return self.repo(self.release, "rev-parse", "HEAD")

    def _install(self, root, check=False):
        if not check:
            if (root/updates.MANIFEST).exists():
                subprocess.run([sys.executable, "-I", "-B", "adapters/codex/build.py"], cwd=root,
                               stdout=subprocess.PIPE, check=True)
            self.cached = updates.cache()/inspect_build(self.bundle)["version"]
            shutil.copytree(self.bundle, self.cached, dirs_exist_ok=True)
        if self.cached.name == self.broken and check:
            raise updates.UpdateError("simulated validation failure")

    def test_pinned_fast_forward_and_verification(self):
        result = updates.execute("apply", self.after)
        self.assertEqual(result["installedVersion"], "1.1.0")
        self.assertEqual(self.repo(self.root, "rev-parse", "HEAD"), self.after)
        self.assertEqual(inspect_build(self.cached)["sourceCommit"], self.after)
        self.assertEqual(self.repo(self.root, "status", "--porcelain"), "")
        self.assertEqual(self.settings.read_text(), "# unrelated local settings")
        self.assertEqual(updates.execute("check")["status"], "current")

    def test_receipt_failure_restores_git_and_old_cache(self):
        self.broken = "1.1.0"
        with self.assertRaisesRegex(updates.UpdateError, "已恢复并核对"):
            updates.execute("apply", self.after)
        self.assertEqual(self.repo(self.root, "rev-parse", "HEAD"), self.before)
        self.assertEqual(updates.local(self.cached), ("1.0.0", self.before))
        self.assertEqual(self.settings.read_text(), "# unrelated local settings")
        self.assertEqual(self.repo(self.root, "status", "--porcelain"), "")

    def test_dirty_other_branch_and_unrelated_origin_refused(self):
        personal = self.root/"personal.txt"
        personal.write_text("keep")
        with self.assertRaisesRegex(updates.UpdateError, "本地修改"):
            updates.execute("apply", self.after)
        self.assertEqual(personal.read_text(), "keep")
        personal.unlink()
        self.repo(self.root, "switch", "-c", "feature-local-example")
        with self.assertRaisesRegex(updates.UpdateError, "默认发布分支"):
            updates.execute("apply", self.after)
        self.repo(self.root, "switch", updates.BRANCH)
        self.repo(self.root, "remote", "set-url", "origin", "https://example.org/unrelated.git")
        with self.assertRaisesRegex(updates.UpdateError, "origin"):
            updates.execute("apply", self.after)
        self.install.assert_not_called()
        self.assertEqual(self.repo(self.root, "rev-parse", "HEAD"), self.before)

    def test_moved_release_needs_new_approval(self):
        self.publish("1.2.0")
        with self.assertRaisesRegex(updates.UpdateError, "发布提交已变化"):
            updates.execute("apply", self.after)
        self.assertEqual(updates.execute("check")["latestVersion"], "1.2.0")
        with self.assertRaisesRegex(updates.UpdateError, "确认的提交"):
            updates.execute("apply", self.after)
        self.assertEqual(self.repo(self.root, "rev-parse", "HEAD"), self.before)

    def test_release_moved_during_fetch_cannot_advance_checkout(self):
        self.publish("1.2.0")
        with patch.object(upgrade, "tip", return_value=self.after):
            with self.assertRaisesRegex(updates.UpdateError, "已确认目标不同"):
                updates.execute("apply", self.after)
        self.assertEqual(self.repo(self.root, "rev-parse", "HEAD"), self.before)
        self.assertEqual(updates.local(self.cached), ("1.0.0", self.before))

    def test_workshop_upgrade_and_recovery_preserve_offline_files(self):
        original = self.root
        self.root = self.tmp/"extracted kit"
        self.bundle = self.root/"plugins/devassist"
        shutil.copytree(original/"plugins/devassist", self.bundle)
        guide = self.root/"lesson.html"
        guide.write_text("preserve")
        self.broken = "1.1.0"
        with self.assertRaisesRegex(updates.UpdateError, "已恢复"):
            updates.execute("apply", self.after)
        self.assertEqual(updates.local(self.cached), ("1.0.0", self.before))
        self.broken = None
        self.assertEqual(updates.execute("apply", self.after)["installedVersion"], "1.1.0")
        self.assertEqual(guide.read_text(), "preserve")
        self.assertFalse((self.root/".git").exists())
