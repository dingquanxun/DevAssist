#!/usr/bin/env python3
"""Assemble a self-contained local Codex plugin from the shared sources."""

import argparse
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile, ZipInfo


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from yunxiao_core.integrity import write_build_info

OUTPUT = ROOT / "plugins" / "devassist"
GENERATED_MARKER = ".generated-by-codex-build"
LEGACY_MODULES = ("workitem_context", "sprint_query", "list_sprint_items", "sprint_setup", "agent_task")
IGNORED_FILES = shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store")


def assemble(bundle):
    shutil.copytree(ROOT / "yunxiao_core", bundle / "yunxiao_core", ignore=IGNORED_FILES)
    shutil.copytree(ROOT / "skills", bundle / "skills", ignore=IGNORED_FILES)
    shutil.copytree(ROOT / "hooks", bundle / "hooks", ignore=IGNORED_FILES)
    shutil.copy2(ROOT / "yunxiao_cli.py", bundle / "yunxiao_cli.py")
    (bundle / "scripts").mkdir()
    for filename in ("configure_token.py", "start_codex.py"):
        shutil.copy2(ROOT / "scripts" / filename, bundle / "scripts" / filename)
    shutil.copy2(Path(__file__).with_name("plugin.json"), bundle / "plugin.json")
    shutil.copytree(Path(__file__).with_name("assets"), bundle / "assets", ignore=IGNORED_FILES)

    legacy = bundle / "skills" / "yunxiao-workflow" / "scripts"
    legacy.mkdir()
    for name in LEGACY_MODULES:
        (legacy / f"{name}.py").write_text(f'''#!/usr/bin/env python3
"""Compatibility entry point for the bundled {name} command."""

from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    from yunxiao_core.{name} import main

    sys.exit(main())
''', encoding="utf-8")
    (bundle / GENERATED_MARKER).write_text("Built by adapters/codex/build.py.\n", encoding="utf-8")


def build():
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".devassist-build-", dir=OUTPUT.parent) as directory:
        staging = Path(directory)
        bundle = staging / OUTPUT.name
        bundle.mkdir()
        assemble(bundle)
        write_build_info(ROOT, bundle)

        if OUTPUT.is_symlink() or (OUTPUT.exists() and not (OUTPUT / GENERATED_MARKER).is_file()):
            raise RuntimeError(f"构建输出位置已有其他内容，请先确认目录 {OUTPUT}")

        previous = staging / "previous"
        if OUTPUT.exists():
            OUTPUT.rename(previous)
        try:
            bundle.rename(OUTPUT)
        except OSError:
            if previous.exists() and not OUTPUT.exists():
                previous.rename(OUTPUT)
            raise
    return OUTPUT


def refresh_workshop(bundle):
    """Replace the packaged plugin and installer, preserving the offline lessons."""
    archive = ROOT / "docs/workshop/DevAssist-workshop.zip"
    prefix = "DevAssist-workshop/"
    plugin = prefix + "plugins/devassist/"
    with TemporaryDirectory(dir=archive.parent) as directory:
        staged = Path(directory) / archive.name
        with ZipFile(archive) as old, ZipFile(staged, "w", compression=ZIP_DEFLATED) as new:
            for info in old.infolist():
                if info.filename.startswith(plugin):
                    continue
                relative = info.filename.removeprefix(prefix)
                if relative in (".claude-plugin/marketplace.json", "scripts/install.py",
                                "scripts/configure_token.py", "scripts/start_codex.py"):
                    new.writestr(info, (ROOT / relative).read_bytes())
                else:
                    new.writestr(info, old.read(info))
            for path in sorted(bundle.rglob("*")):
                if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
                    name = plugin + path.relative_to(bundle).as_posix()
                    info = ZipInfo(name)
                    info.external_attr = 0o100644 << 16
                    new.writestr(info, path.read_bytes(), compress_type=ZIP_DEFLATED)
        staged.replace(archive)
    return archive


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="构建 DevAssist 本地插件")
    parser.add_argument("--workshop", action="store_true", help="同步更新团队练习包内的插件和安装脚本")
    args = parser.parse_args()
    try:
        bundle = build()
        print(bundle)
        if args.workshop:
            print(refresh_workshop(bundle))
    except (OSError, RuntimeError, ValueError, BadZipFile) as error:
        print(error, file=sys.stderr)
        sys.exit(1)
