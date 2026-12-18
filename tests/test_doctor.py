import contextlib
import io
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent


from yunxiao_core import doctor


class _FakeShutil:

    def __init__(self):
        self.found = {}

    def which(self, name):
        return self.found.get(name)


class _FakeSubprocess:

    def __init__(self):
        self.stdout = ""
        self.error = None
        self.calls = []

    def run(self, cmd, **kwargs):
        self.calls.append((list(cmd), kwargs))
        if self.error is not None:
            raise self.error
        return types.SimpleNamespace(stdout=self.stdout, stderr="", returncode=0)


class _StubIntegrity:

    def __init__(self):
        self.build = {"status": "valid"}
        self.compare = {"matches": True}
        self.inspect_error = None
        self.compare_error = None
        self.inspected = []
        self.compared = []

    def inspect_build(self, root):
        self.inspected.append(root)
        if self.inspect_error is not None:
            raise self.inspect_error
        return dict(self.build)

    def compare_builds(self, root, target):
        self.compared.append((root, target))
        if self.compare_error is not None:
            raise self.compare_error
        return dict(self.compare)


class _ConfigStub:

    def __init__(self):
        self.error = None

    def __call__(self):
        if self.error is not None:
            raise self.error
        return {}


class DoctorTestCase(unittest.TestCase):

    isolate_loader = True

    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.tools = _FakeShutil()
        self.runner = _FakeSubprocess()
        self.integrity = _StubIntegrity()
        self.loader = _ConfigStub()
        stack.enter_context(mock.patch.object(doctor, "shutil", self.tools))
        stack.enter_context(mock.patch.object(doctor, "subprocess", self.runner))
        stack.enter_context(mock.patch.object(doctor, "inspect_build", self.integrity.inspect_build))
        stack.enter_context(mock.patch.object(doctor, "compare_builds", self.integrity.compare_builds))
        if self.isolate_loader:
            stack.enter_context(mock.patch.object(doctor, "load_config", self.loader))
        stack.enter_context(mock.patch.dict(os.environ, clear=True))
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.home = Path(home.name)
        stack.enter_context(mock.patch.object(Path, "home", lambda: self.home))

    def run_doctor(self, argv=(), *, commands=None, prog=None):
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = doctor.main(list(argv), commands=commands, prog=prog)
        return code, buffer.getvalue()


class EnvironmentReportTest(DoctorTestCase):
    def test_reports_interpreter_entry_root_and_inspection(self):
        code, raw = self.run_doctor()
        report = json.loads(raw)
        self.assertEqual(code, 0)
        self.assertEqual(report["python"], sys.executable)
        self.assertEqual(Path(report["entry"]), Path(sys.argv[0]).resolve())
        root = self.integrity.inspected[0]
        self.assertIsInstance(root, Path)
        self.assertEqual(root, Path(doctor.__file__).resolve().parent.parent)
        self.assertEqual(report["root"], str(root))
        for key in ("python", "entry", "root", "commands", "build",
                    "dependencies", "services", "config", "ok"):
            self.assertIn(key, report)

    def test_reports_plugin_commands_even_when_tools_missing(self):
        code, raw = self.run_doctor(commands=["workitem", "config"])
        self.assertEqual(json.loads(raw)["commands"], ["config", "workitem"])

    def test_missing_optional_dependencies_still_succeed(self):
        code, raw = self.run_doctor()
        report = json.loads(raw)
        self.assertEqual(code, 0)
        self.assertEqual(report["commands"], [])
        self.assertEqual(report["dependencies"], {
            "git": {"available": False},
            "glab": {"available": False},
            "aliyun": {"available": False},
        })


class VersionParsingTest(DoctorTestCase):
    def test_extracts_strict_version_and_drops_noise(self):
        self.tools.found = {"aliyun": "/opt/aliyun"}
        self.runner.stdout = "aliyun-cli-devops 3.0.197 (build noisy-tail)\n"
        code, raw = self.run_doctor()
        report = json.loads(raw)
        self.assertEqual(report["dependencies"]["aliyun"],
                         {"available": True, "version": "3.0.197", "devopsAvailable": True})
        self.assertNotIn("noisy-tail", raw)  # 原始 stdout 不进入报告
        cmd, kwargs = self.runner.calls[0]
        self.assertEqual(cmd, ["/opt/aliyun", "devops", "version"])
        self.assertTrue(kwargs.get("capture_output"))
        self.assertGreater(kwargs.get("timeout", 0), 0)

    def test_output_without_version_keeps_null(self):
        self.tools.found = {"aliyun": "/opt/aliyun"}
        self.runner.stdout = "not-a-version-at-all"
        code, raw = self.run_doctor()
        report = json.loads(raw)
        self.assertIsNone(report["dependencies"]["aliyun"]["version"])
        self.assertNotIn("not-a-version-at-all", raw)

    def test_subprocess_error_keeps_null_and_stays_silent(self):
        self.tools.found = {"aliyun": "/opt/aliyun"}
        self.runner.error = RuntimeError("sensitive-run-detail")
        code, raw = self.run_doctor()
        report = json.loads(raw)
        self.assertIsNone(report["dependencies"]["aliyun"]["version"])
        self.assertEqual(code, 0)  # 可选依赖异常不致命
        self.assertNotIn("sensitive-run-detail", raw)

    def test_only_aliyun_spawns_subprocess(self):
        self.tools.found = {"git": "/usr/bin/git", "glab": "/usr/bin/glab",
                            "aliyun": "/opt/aliyun"}
        self.run_doctor()
        self.assertEqual(len(self.runner.calls), 1)


class SecretSafetyTest(DoctorTestCase):
    SECRETS = {
        "ALIBABA_CLOUD_YUNXIAO_ACCESS_TOKEN": "yunxiao-secret-token",
        "ALIBABA_CLOUD_YUNXIAO_ORGANIZATION_ID": "org-secret-id",
        "JENKINS_URL": "https://ci.example.invalid",
        "JENKINS_USER": "bot-user",
        "JENKINS_API_TOKEN": "jenkins-secret-token",
    }

    def test_credentials_never_leak_into_output(self):
        with mock.patch.dict(os.environ, self.SECRETS, clear=True):
            code, raw = self.run_doctor()
        report = json.loads(raw)
        self.assertEqual(report["services"]["yunxiao"]["status"], "configured_unverified")
        self.assertEqual(report["services"]["jenkins"]["status"], "configured_unverified")
        for value in self.SECRETS.values():
            self.assertNotIn(value, raw)
        for name in self.SECRETS:
            self.assertNotIn(name, raw)


class AuthorizationStateTest(DoctorTestCase):
    def _services(self, **env):
        with mock.patch.dict(os.environ, env, clear=True):
            report = json.loads(self.run_doctor()[1])
        return report["services"]

    def test_no_credentials_reports_missing(self):
        services = self._services()
        self.assertEqual(services["yunxiao"]["status"], "missing_token")
        self.assertEqual(services["jenkins"]["status"], "missing_config")

    def test_yunxiao_token_without_org_or_base(self):
        services = self._services(ALIBABA_CLOUD_YUNXIAO_ACCESS_TOKEN="demo-token-123")
        self.assertEqual(services["yunxiao"]["status"], "missing_config")

    def test_yunxiao_complete_with_organization_id(self):
        services = self._services(ALIBABA_CLOUD_YUNXIAO_ACCESS_TOKEN="demo-token-123",
                                  ALIBABA_CLOUD_YUNXIAO_ORGANIZATION_ID="o")
        self.assertEqual(services["yunxiao"]["status"], "configured_unverified")

    def test_yunxiao_complete_with_base_url(self):
        services = self._services(ALIBABA_CLOUD_YUNXIAO_ACCESS_TOKEN="demo-token-123",
                                  ALIBABA_CLOUD_YUNXIAO_API_BASE_URL="https://api")
        self.assertEqual(services["yunxiao"]["status"], "configured_unverified")

    def test_jenkins_partial_credentials(self):
        self.assertEqual(self._services(JENKINS_URL="u")["jenkins"]["status"], "missing_token")
        self.assertEqual(self._services(JENKINS_USERNAME="u")["jenkins"]["status"], "missing_token")

    def test_jenkins_full_pair_variants(self):
        triple = self._services(JENKINS_URL="u", JENKINS_USER="u", JENKINS_API_TOKEN="demo-token-123")
        pair = self._services(JENKINS_URL="u", JENKINS_USERNAME="u", JENKINS_TOKEN="demo-token-123")
        self.assertEqual(triple["jenkins"]["status"], "configured_unverified")
        self.assertEqual(pair["jenkins"]["status"], "configured_unverified")

    def test_gitlab_is_always_unverifiable(self):
        gitlab = self._services()["gitlab"]
        self.assertEqual(gitlab["status"], "unverified")
        self.assertIn("无法离线推断", gitlab["reason"])


class FailureHandlingTest(DoctorTestCase):
    def test_valid_source_and_unverified_do_not_fail(self):
        for status in ("valid", "source"):
            self.integrity.build = {"status": status}
            code, _ = self.run_doctor()
            self.assertEqual(code, 0, status)

    def test_modified_build_exits_nonzero(self):
        self.integrity.build = {"status": "modified"}
        code, raw = self.run_doctor()
        report = json.loads(raw)
        self.assertNotEqual(code, 0)
        self.assertFalse(report["ok"])
        self.assertIn("build_modified", report["problems"])

    def test_inspect_exception_degrades_to_unverified(self):
        self.integrity.inspect_error = RuntimeError("integrity-secret-detail")
        code, raw = self.run_doctor()
        report = json.loads(raw)
        self.assertEqual(code, 1)
        self.assertEqual(report["build"], {"status": "unverified"})
        self.assertNotIn("integrity-secret-detail", raw)

    def test_load_config_failure_marks_config_invalid(self):
        self.loader.error = ValueError("config-secret-detail")
        code, raw = self.run_doctor()
        report = json.loads(raw)
        self.assertNotEqual(code, 0)
        self.assertEqual(report["config"]["state"], "invalid")
        self.assertIn("config_invalid", report["problems"])
        self.assertNotIn("config-secret-detail", raw)

    def test_multiple_problems_are_all_reported(self):
        self.integrity.build = {"status": "modified"}
        self.loader.error = ValueError("x")
        self.integrity.compare = {"matches": False}
        code, raw = self.run_doctor(["--compare", "/other"])
        report = json.loads(raw)
        self.assertNotEqual(code, 0)
        self.assertEqual(report["problems"],
                         ["build_modified", "config_invalid", "compare_mismatch"])


class CompareTest(DoctorTestCase):
    def test_matching_build_exits_zero_and_uses_default_root(self):
        self.integrity.compare = {"matches": True, "说明": "无差异"}
        code, raw = self.run_doctor(["--compare", "/other/checkout"])
        report = json.loads(raw)
        self.assertEqual(code, 0)
        self.assertEqual(report["compare"], {"matches": True, "说明": "无差异"})
        root, target = self.integrity.compared[0]
        self.assertEqual(root, Path(doctor.__file__).resolve().parent.parent)
        self.assertEqual(target, Path("/other/checkout"))

    def test_mismatch_exits_nonzero_with_difference_details(self):
        self.integrity.compare = {"matches": False, "差异": ["构建指纹不同: aaa 对 bbb"]}
        code, raw = self.run_doctor(["--compare", "/other/checkout"])
        report = json.loads(raw)
        self.assertNotEqual(code, 0)
        self.assertFalse(report["compare"]["matches"])
        self.assertIn("compare_mismatch", report["problems"])
        self.assertIn("构建指纹不同", raw)

    def test_compare_exception_reports_mismatch_without_leak(self):
        self.integrity.compare_error = OSError("compare-secret-detail")
        code, raw = self.run_doctor(["--compare", "/other/checkout"])
        report = json.loads(raw)
        self.assertNotEqual(code, 0)
        self.assertFalse(report["compare"]["matches"])
        self.assertNotIn("compare-secret-detail", raw)

    def test_compare_never_touches_sys_path(self):
        before = list(sys.path)
        self.run_doctor(["--compare", "/other/checkout"])
        self.assertEqual(sys.path, before)

    def test_output_uses_unescaped_unicode(self):
        self.integrity.compare = {"matches": False, "差异": "中文差异说明"}
        code, raw = self.run_doctor(["--compare", "/x"])
        self.assertNotIn("\\u", raw)
        self.assertIn("中文差异说明", raw)


class ConfigSourceTest(DoctorTestCase):
    def test_plugin_config_path_env_wins(self):
        with mock.patch.dict(os.environ, {"YUNXIAO_CONFIG_PATH": "/私有/配置.json"}):
            code, raw = self.run_doctor()
        report = json.loads(raw)
        self.assertEqual(report["config"], {"source": "env", "state": "ok"})
        self.assertNotIn("/私有/配置.json", raw)  # 只给来源分类,不输出路径

    def test_user_config_file_detected(self):
        target = self.home / ".config" / "yunxiao-plugin" / "config.json"
        target.parent.mkdir(parents=True)
        target.write_text('{"secret": "配置内容"}', encoding="utf-8")
        code, raw = self.run_doctor()
        report = json.loads(raw)
        self.assertEqual(report["config"], {"source": "user", "state": "ok"})
        self.assertNotIn("配置内容", raw)  # 不输出配置内容

    def test_builtin_default_when_nothing_configured(self):
        code, raw = self.run_doctor()
        self.assertEqual(json.loads(raw)["config"], {"source": "builtin", "state": "ok"})
