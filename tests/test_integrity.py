import json
import os
import tempfile
import unittest
from pathlib import Path

from yunxiao_core.integrity import compare_builds, inspect_build, write_build_info


def _make_plugin(root, is_src=False, version="1.0.0", cmds=("run", "check"), body="X = 1\n"):
    root = Path(root)
    (root / "yunxiao_core").mkdir(parents=True, exist_ok=True)
    (root / "skills" / "demo").mkdir(parents=True, exist_ok=True)
    entries = ", ".join(f'"{c}": None' for c in cmds)
    (root / "yunxiao_cli.py").write_text(f"{body}COMMANDS = {{{entries}}}\n", encoding="utf-8")
    (root / "yunxiao_core" / "mod.py").write_text("VAL = 1\n", encoding="utf-8")
    (root / "skills" / "demo" / "compat.sh").write_text("echo ok\n", encoding="utf-8")
    m = root / "adapters" / "codex" / "plugin.json" if is_src else root / "plugin.json"
    m.parent.mkdir(parents=True, exist_ok=True)
    m.write_text(json.dumps({"version": version}), encoding="utf-8")
    return root


class IntegrityTests(unittest.TestCase):
    def test_icon_is_checked_in_the_source_and_the_installed_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = _make_plugin(Path(tmp) / "src", is_src=True)
            bnd = _make_plugin(Path(tmp) / "bundle")
            source_icon = src / "adapters" / "codex" / "assets" / "logo.png"
            installed_icon = bnd / "assets" / "logo.png"
            for icon in (source_icon, installed_icon):
                icon.parent.mkdir()
                icon.write_bytes(b"initial icon")
            write_build_info(src, bnd)
            self.assertTrue(compare_builds(src, bnd)["matches"])
            source_icon.write_bytes(b"updated icon")
            self.assertFalse(compare_builds(src, bnd)["matches"])
            installed_icon.unlink()
            self.assertEqual(inspect_build(bnd)["status"], "modified")

    def test_write_inspect_and_compare(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = _make_plugin(Path(tmp) / "src", is_src=True)
            bnd = _make_plugin(Path(tmp) / "bundle", is_src=False)
            info = write_build_info(src, bnd)
            self.assertIsNone(info["sourceCommit"])
            insp = inspect_build(bnd)
            self.assertEqual(insp["status"], "valid")
            self.assertEqual(insp["commands"], ["check", "run"])
            self.assertTrue(compare_builds(src, bnd)["matches"])

    def test_old_bundle_unverified_and_missing_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = _make_plugin(Path(tmp) / "src", is_src=True, cmds=("run", "check", "sync"))
            old = _make_plugin(Path(tmp) / "old", is_src=False, cmds=("run",))
            res = compare_builds(src, old)
            self.assertFalse(res["matches"])
            self.assertEqual(res["missingCommands"], ["check", "sync"])
            self.assertEqual(res["target"]["status"], "unverified")

    def test_tampering_and_same_version_diff(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = _make_plugin(Path(tmp) / "src", is_src=True)
            b1 = _make_plugin(Path(tmp) / "b1", is_src=False)
            b2 = _make_plugin(Path(tmp) / "b2", is_src=False)
            write_build_info(src, b1)
            (b2 / "skills" / "demo" / "extra.py").write_text("Z = 9\n", encoding="utf-8")
            write_build_info(src, b2)
            self.assertFalse(compare_builds(b1, b2)["matches"])
            (b1 / "yunxiao_core" / "rogue.py").write_text("HACK = 1\n", encoding="utf-8")
            self.assertEqual(inspect_build(b1)["status"], "modified")
            (b2 / "plugin.json").write_text(json.dumps({"version": "1.0.1"}), encoding="utf-8")
            self.assertEqual(inspect_build(b2)["status"], "modified")

    def test_readonly_safety_and_symlink_rejection(self):
        with tempfile.TemporaryDirectory() as tmp:
            trap = Path(tmp) / "trap.txt"
            bnd = _make_plugin(
                Path(tmp) / ".codex" / "plugins" / "cache" / "p1",
                body=f'raise RuntimeError("不得执行")\n',
            )
            insp = inspect_build(bnd)
            self.assertEqual(insp["kind"], "installed")
            self.assertFalse(trap.exists())
            outside = Path(tmp) / "secret.txt"
            outside.write_text("SECRET_TOKEN", encoding="utf-8")
            os.symlink(outside, bnd / "skills" / "demo" / "link.txt")
            with self.assertRaises(ValueError) as ctx:
                inspect_build(bnd)
            self.assertNotIn("SECRET_TOKEN", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
