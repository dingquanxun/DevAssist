import io
import json
from pathlib import Path
import subprocess
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch
import xml.etree.ElementTree as ET
from zipfile import ZipFile

from docs.workshop import jenkins_macos as demo


class WorkshopMaterialsTests(unittest.TestCase):
    def test_team_downloads_include_setup_and_verification_for_each_service(self):
        docs = Path(demo.__file__).resolve().parent
        with ZipFile(docs / "DevAssist-workshop.zip") as kit:
            prefix = "DevAssist-workshop/"
            plugin = prefix + "plugins/devassist/"
            setup = "scripts/configure_token.py"
            self.assertEqual(kit.read(prefix + setup), (docs.parents[1] / setup).read_bytes())
            self.assertEqual(kit.read(plugin + setup), kit.read(prefix + setup))
            self.assertEqual(kit.read(plugin + "plugin.json"),
                             (docs.parents[1] / "adapters/codex/plugin.json").read_bytes())
            guide = kit.read("DevAssist-workshop/开始使用.html").decode("utf-8")
        with ZipFile(docs / "DevAssist.pptx") as deck:
            slides = "\n".join("".join(ET.fromstring(deck.read(name)).itertext())
                               for name in deck.namelist()
                               if name.startswith("ppt/slides/slide") and name.endswith(".xml"))
        for label, text in [("slides", slides), ("guide", guide),
                            ("README", (docs.parents[1] / "README.md").read_text(encoding="utf-8"))]:
            with self.subTest(label=label):
                for term in ("configure_token.py", "Personal access tokens", "read_api", "2 3",
                             "Add new Token", "$devassist:gitlab", "$devassist:yunxiao-workflow",
                             "$devassist:agent-start"):
                    self.assertTrue(term in text, f"{label} is missing {term}")
                for old in ("$yunxiao:", "jenkins_macos.py", "write_repository", "glab auth login"):
                    self.assertFalse(old in text, f"{label} still refers to {old}")


class JenkinsWorkshopTests(unittest.TestCase):
    root = "https://ci.example.com/jenkins"
    job = root + "/job/web/"

    def setUp(self):
        platform = patch.object(demo.sys, "platform", "darwin")
        platform.start()
        self.addCleanup(platform.stop)
        access = patch.object(demo.subprocess, "run", return_value=subprocess.CompletedProcess(
            [], 0, stdout=b"synthetic-demo-value\n"))
        self.read_key = access.start()
        self.addCleanup(access.stop)

    def test_keychain_lookup_is_scoped_and_report_contains_only_build_summary(self):
        output = io.StringIO()
        record = {"number": 27, "result": "SUCCESS", "timestamp": 123, "extra": "synthetic-demo-value"}
        with patch.object(demo.JenkinsClient, "_read", return_value=record) as read, redirect_stdout(output):
            self.assertEqual(demo.main([self.root + "/", "lin", self.job]), 0)
        cmd = self.read_key.call_args.args[0]
        self.assertEqual(cmd, ["/usr/bin/security", "find-generic-password", "-s",
                               "DevAssist Jenkins " + self.root, "-a", "lin", "-w"])
        self.assertTrue(self.read_key.call_args.kwargs["capture_output"])
        self.assertEqual(read.call_args.args[0], self.job + "lastBuild")
        self.assertEqual(json.loads(output.getvalue()),
                         {"number": 27, "result": "SUCCESS", "url": self.job + "27/"})

    def test_reject_invalid_job_before_asking_for_keychain_access(self):
        for link in ["http://ci.example.com/jenkins/job/web/", "https://elsewhere.example.com/job/web/",
                     "https://ci.example.com/job/web/", self.job + "27/", self.job + "?token=invalid"]:
            with self.subTest(link=link), self.assertRaises(ValueError):
                demo.latest(self.root, "lin", link)
        self.read_key.assert_not_called()

    def test_access_denied_never_forwards_command_output_or_calls_jenkins(self):
        self.read_key.side_effect = subprocess.CalledProcessError(1, ["security"], stderr=b"private-data")
        err = io.StringIO()
        with patch.object(demo.JenkinsClient, "build") as build, redirect_stderr(err):
            self.assertEqual(demo.main([self.root, "lin", self.job]), 1)
        self.assertIn("钥匙串", err.getvalue())
        self.assertNotIn("private-data", err.getvalue())
        build.assert_not_called()

    def test_non_mac_does_not_attempt_a_keychain_lookup(self):
        with patch.object(demo.sys, "platform", "linux"), self.assertRaisesRegex(RuntimeError, "macOS"):
            demo.latest(self.root, "lin", self.job)
        self.read_key.assert_not_called()
