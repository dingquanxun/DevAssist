#!/usr/bin/env python3
"""Install the local Yunxiao plugin for Codex. No cloud account is required."""
import argparse
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
BUNDLE = ROOT / "plugins" / "yunxiao"
SOURCE = (ROOT / "adapters" / "codex" / "plugin.json").is_file()
if __name__ == "__main__":
    sys.dont_write_bytecode = True
    if sys.version_info < (3, 9):
        sys.exit("请使用 Python 3.9 或更高版本。")
    sys.path.insert(0, str(ROOT if SOURCE else BUNDLE))
from yunxiao_core.cli_io import CREDENTIAL_VARIABLES
from yunxiao_core.desktop_auth import configured
from yunxiao_core.integrity import compare_builds, inspect_build

MARKET = "yunxiao-local"
PLUGIN = "yunxiao@" + MARKET


def run(args, *, probe=False, timeout=45):
    # Only report the failing command. Third-party stderr can contain credentials.
    env = {k: v for k, v in os.environ.items() if k not in CREDENTIAL_VARIABLES}
    try:
        result = subprocess.run(args, cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        if probe:
            return ""
        raise RuntimeError(f"无法执行或超时，请检查 {' '.join(args)}") from None
    if result.returncode:
        if probe:
            return ""
        raise RuntimeError(f"执行失败（退出码 {result.returncode}） {' '.join(args)}")
    return result.stdout.decode("utf-8", "replace").strip()


def plugin(*args):
    raw = run(["codex", "plugin", *args, "--json"])
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return data
    except ValueError:
        pass
    raise RuntimeError("Codex 插件命令未返回预期的 JSON，请检查 Codex CLI 版本。")


def package(name):
    if name == "codex" and shutil.which("npm"):
        return ["npm", "install", "-g", "@openai/codex"]
    if shutil.which("brew"):
        if name == "codex":
            return ["brew", "install", "--cask", "codex"] if sys.platform == "darwin" else None
        return ["brew", "install", "aliyun-cli" if name == "aliyun" else name]
    return None


def ready(name, cmd, pattern):
    found = re.search(pattern, run(cmd, probe=True))
    return bool(found and (name != "git" or tuple(map(int, found.groups())) >= (2, 38)))


def dependencies(check, gitlab):
    checks = [
        ("git", ["git", "--version"], r"git version (\d+)\.(\d+)"),
        ("codex", ["codex", "--version"], r"codex(?:-cli)? \d"),
        ("aliyun", ["aliyun", "version"], r"\d+\.\d+"),
        ("aliyun-cli-devops", ["aliyun", "devops", "version"], r"aliyun-cli-devops \d+\.\d+"),
    ]
    if gitlab:
        checks.append(("glab", ["glab", "--version"], r"glab (?:version )?\d"))
    missing = []
    for name, cmd, pattern in checks:
        if ready(name, cmd, pattern):
            continue
        if name == "aliyun-cli-devops":
            install = ["aliyun", "plugin", "install", "--names", name] if "aliyun" not in missing else None
        else:
            install = package(name)
        if install and not check:
            print("正在执行", " ".join(install), flush=True)
            run(install, timeout=900)
            if ready(name, cmd, pattern):
                continue
        missing.append(name)
    if missing:
        raise RuntimeError("缺少或版本不可用 " + "、".join(missing) +
                           "。请按当前系统的官方安装说明补齐，检查 PATH 后重跑。合入预检需要 Git 2.38+。")


def marketplace_exists():
    entries = plugin("marketplace", "list").get("marketplaces")
    if not isinstance(entries, list) or any(not isinstance(row, dict) for row in entries):
        raise RuntimeError("无法核对插件源，请检查 codex plugin marketplace list --json。")
    matches = [row for row in entries if row.get("name") == MARKET]
    if not matches:
        return False
    source = matches[0].get("marketplaceSource") or {}
    if (len(matches) != 1 or not isinstance(source, dict) or source.get("sourceType") != "local"
            or not source.get("source") or Path(source["source"]).resolve() != ROOT):
        raise RuntimeError("已有同名 yunxiao-local 指向其他位置。请先核对原目录，未覆盖或移除原插件源。")
    return True


def matches(base, target):
    try:
        return compare_builds(base, target)["matches"]
    except (OSError, ValueError):
        return False


def enabled(version):
    rows = plugin("list", "--marketplace", MARKET).get("installed")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise RuntimeError("无法核对已安装的插件列表。")
    return any(row.get("pluginId") == PLUGIN and row.get("installed") is True
               and row.get("enabled") is True and row.get("version") == version for row in rows)


def install(check):
    registered = marketplace_exists()
    if not SOURCE:
        if inspect_build(BUNDLE)["status"] != "valid":
            raise RuntimeError("预构建包校验失败。请重新获取完整安装包。")
    elif not matches(ROOT, BUNDLE):
        if check:
            raise RuntimeError("缺少本地构建或构建与源码不一致。请去掉 --check 运行安装。")
        from adapters.codex.build import build
        build()
        if not matches(ROOT, BUNDLE):
            raise RuntimeError("构建与源码不一致，已停止安装。")
    if not registered:
        if check:
            raise RuntimeError("尚未注册 yunxiao-local。")
        plugin("marketplace", "add", ".")
        if not marketplace_exists():
            raise RuntimeError("注册后未找到 yunxiao-local。")
    version = inspect_build(BUNDLE)["version"]
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser()
    cached = home / "plugins" / "cache" / MARKET / "yunxiao" / version
    if enabled(version) and matches(BUNDLE, cached):
        return version
    if check:
        raise RuntimeError("插件尚未启用，或安装内容与构建不一致。请去掉 --check 运行安装。")
    result = plugin("add", PLUGIN)
    if (result.get("pluginId") != PLUGIN or result.get("version") != version
            or not result.get("installedPath") or not enabled(version)):
        raise RuntimeError("插件安装后未能确认版本或启用状态。")
    if not matches(BUNDLE, Path(result["installedPath"])):
        raise RuntimeError("Codex 实际安装的文件与构建不一致。")
    return version


def main(argv=None):
    parser = argparse.ArgumentParser(description="检查依赖，构建并安装云效 Codex 插件。无需 Token。")
    parser.add_argument("--check", action="store_true", help="仅检查，不安装依赖、不构建、不注册")
    parser.add_argument("--with-gitlab", action="store_true", help="同时准备查询 GitLab MR 所需的 glab")
    args = parser.parse_args(argv)
    try:
        dependencies(args.check, args.with_gitlab)
        version = install(args.check)
    except (OSError, ValueError, TypeError):
        print("请检查本地文件权限、构建目录和 Codex CLI 返回格式。", file=sys.stderr)
        return 1
    except RuntimeError as error:
        print(error, file=sys.stderr)
        return 1
    print(f"云效插件 {version} 已启用，依赖、构建和安装文件核对通过。")
    if sys.platform.startswith("linux") and not Path("/usr/bin/secret-tool").is_file():
        print("桌面凭据还需系统的 secret-tool 和 Secret Service。请先补齐这两项。")
    if configured():
        print("本机已有桌面账号配置，未联网验证。可直接在 Codex 桌面端新开对话。")
        print("仅在需要更换 Token 或组织时，才需本人重新运行以下命令。")
    else:
        print("桌面端待配置。请本人在本机终端运行一次以下命令，按提示粘贴 Token。请勿发到聊天里。")
    command = [sys.executable, str(ROOT / "scripts" / "configure_token.py")]
    if os.name == "nt":
        print("& " + " ".join("'" + part.replace("'", "''") + "'" for part in command))
    else:
        print(shlex.join(command))
    return 0


if __name__ == "__main__":
    sys.exit(main())
