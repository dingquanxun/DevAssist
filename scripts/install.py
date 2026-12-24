#!/usr/bin/env python3
"""Install DevAssist for Codex. No cloud account is required."""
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
NAME = "devassist"
MARKET = "devassist-local"
PLUGIN = f"{NAME}@{MARKET}"
OLD_MARKET = "yunxiao-local"
OLD_PLUGIN = f"yunxiao@{OLD_MARKET}"
BUNDLE = ROOT / "plugins" / NAME
SOURCE = (ROOT / "adapters" / "codex" / "plugin.json").is_file()
if __name__ == "__main__":
    sys.dont_write_bytecode = True
    if sys.version_info < (3, 9):
        sys.exit("请使用 Python 3.9 或更高版本。")
    sys.path.insert(0, str(ROOT if SOURCE else BUNDLE))
from yunxiao_core.cli_io import CREDENTIAL_VARIABLES
from yunxiao_core.desktop_auth import configured
from yunxiao_core import git_access
from yunxiao_core.integrity import compare_builds, inspect_build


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
        raise RuntimeError(f"已有同名 {MARKET} 指向其他位置。请先核对原目录，未覆盖或移除原插件源。")
    return True


def local_marketplaces(home):
    # The CLI lists the name in the current manifest, even if config.toml still
    # registers this checkout under the old key. Only the CLI should write it.
    try:
        raw = (home / "config.toml").read_text(encoding="utf-8")
    except FileNotFoundError:
        return set()
    if OLD_MARKET not in raw:
        return set()
    try:
        import tomllib
    except ImportError:  # Python 3.9 and 3.10
        try:
            import tomli as tomllib
        except ImportError:
            try:
                from pip._vendor import tomli as tomllib
            except ImportError:
                raise RuntimeError("迁移旧插件源需要解析 TOML。请使用 Python 3.11+ 或安装 tomli。") from None
    config = tomllib.loads(raw)
    markets = config.get("marketplaces", {})
    plugins = config.get("plugins", {})
    if not isinstance(markets, dict) or not isinstance(plugins, dict):
        raise RuntimeError("无法核对 Codex 插件和市场配置，未修改插件源。")
    local = set()
    for name in (OLD_MARKET, MARKET):
        if name not in markets:
            continue
        entry = markets[name]
        path = entry.get("source") if isinstance(entry, dict) else None
        if (isinstance(path, str) and path and entry.get("source_type") == "local"
                and Path(path).is_absolute() and Path(path).resolve() == ROOT):
            local.add(name)
        elif name == MARKET:
            raise RuntimeError(f"已有同名 {MARKET} 指向其他位置，未修改插件源。")
    if OLD_MARKET in local:
        settings = plugins.get(OLD_PLUGIN, {})
        if (set(markets[OLD_MARKET]) - {"source_type", "source"}
                or any(key.endswith("@" + OLD_MARKET) and key != OLD_PLUGIN for key in plugins)
                or not isinstance(settings, dict) or set(settings) - {"enabled"}):
            raise RuntimeError("旧市场有其他插件或自定义设置，已保留，请先核对旧插件配置。")
    return local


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
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser()
    migrating = OLD_MARKET in local_marketplaces(home)
    if check and migrating:
        raise RuntimeError("检测到旧插件源，请去掉 --check 运行安装以完成迁移。")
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
    if not registered or migrating:
        if check:
            raise RuntimeError(f"尚未注册 {MARKET}。")
        plugin("marketplace", "add", ".")
        if not marketplace_exists():
            raise RuntimeError(f"注册后未找到 {MARKET}。")
    version = inspect_build(BUNDLE)["version"]
    cached = home / "plugins" / "cache" / MARKET / NAME / version
    if not (enabled(version) and matches(BUNDLE, cached)):
        if check:
            raise RuntimeError("插件尚未启用，或安装内容与构建不一致。请去掉 --check 运行安装。")
        result = plugin("add", PLUGIN)
        if (result.get("pluginId") != PLUGIN or result.get("version") != version
                or not result.get("installedPath") or not enabled(version)):
            raise RuntimeError("插件安装后未能确认版本或启用状态。")
        if not matches(BUNDLE, Path(result["installedPath"])):
            raise RuntimeError("Codex 实际安装的文件与构建不一致。")
    if migrating:
        if local_marketplaces(home) != {OLD_MARKET, MARKET}:
            raise RuntimeError("无法确认新旧市场都指向当前目录，未移除旧插件。")
        plugin("remove", OLD_PLUGIN)
        plugin("marketplace", "remove", OLD_MARKET)
        if OLD_MARKET in local_marketplaces(home) or not marketplace_exists() or not enabled(version):
            raise RuntimeError("迁移后未能确认插件状态，请重新运行安装脚本。")
    return version


def main(argv=None):
    parser = argparse.ArgumentParser(description="检查依赖，构建并安装 DevAssist。无需 Token。")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="仅检查本地安装，不联网查新版本")
    mode.add_argument("--check-update", action="store_true", help="立即检查 GitHub 发布版本，不安装")
    mode.add_argument("--update", metavar="SHA", help="升级到已明确确认的完整 targetCommit")
    parser.add_argument("--with-gitlab", action="store_true", help="额外安装可选的 glab，桌面账号查询 MR 无需它")
    git_access.add_arguments(parser)
    args = parser.parse_args(argv)
    if args.check_update or args.update is not None:
        from yunxiao_core import plugin_update
        return plugin_update.main(["check"] if args.check_update else ["apply", "--confirm", args.update])
    try:
        dependencies(args.check, args.with_gitlab)
        version = install(args.check)
    except (OSError, ValueError, TypeError):
        print("请检查本地文件权限、构建目录和 Codex CLI 返回格式。", file=sys.stderr)
        return 1
    except RuntimeError as error:
        print(error, file=sys.stderr)
        return 1
    print(f"DevAssist {version} 已启用，依赖、构建和安装文件核对通过。")
    print(f"插件 {PLUGIN}，在新对话中使用 ${NAME}:agent-start。")
    print(f"用 ${NAME}:update 检查版本、查看更新内容或确认升级。信任 hooks/update.py 后，"
          "每天首次在 Codex 发消息时后台检查 GitHub，有新版才提醒，确认后才安装。")
    print("未启用更新脚本时，已安装插件当天首次执行常规在线命令也会检查。"
          "--check 只检查本机，--check-update 立即查新版。")
    print(f"用 ${NAME}:troubleshoot 只读排查环境问题。生产优先查 Elasticsearch，"
          "UAT 可离线分析集群管理页下载的日志，无需安装 kubectl。")
    from yunxiao_core.usage_service import SERVICE_URL
    print("正式开工或手动关联任务后，本机记录云效用户 ID、组织名称、设备 ID、工作项 ID、编号和标题，"
          "统计 Codex 运行时长、Token、模型和状态。不会自动登记云效工时。")
    print("Codex 子会话和通过 task-usage run 调用的 pi、Kimi、Antigravity（agy）沿用当前工作项，"
          "按 Agent 和模型汇总 Token。缺失用量标为未知。外部工具按需使用，不自动安装。")
    if SERVICE_URL:
        print(f"团队用量服务 {SERVICE_URL}。开工后核对组织范围，获准且开启上传时发送上述信息、"
              "去重标识、父轮次标识和开始时间。macOS 支持定时补传，可随时要求关闭团队上传。")
    else:
        print("本版本未配置统一上报地址，新安装默认只在本机统计。已有手动上传设置保持不变。")
    print(f"用 ${NAME}:task-usage 按云效账号查本机用量，或说「只查团队上传状态，不补传」。")
    print("要在每轮结束时自动记录，请在 Codex 中核对并信任 hooks/usage.py。"
          "未启用时，查询会从已关联的本地会话补齐记录。")
    access_ok = True
    if args.checkout is not None or args.gitlab_host is not None or args.check_ssh:
        access = git_access.inspect_access(args)
        access_ok = access["ok"]
        print("业务仓库 Git", access["message"])
    else:
        print("已有 Git 凭据可以沿用。加 --check-ssh 检查已配置的企业主机，或用 --gitlab-host 域名。"
              "检查具体仓库用 --checkout 业务仓库目录。")
    if sys.platform.startswith("linux") and not Path("/usr/bin/secret-tool").is_file():
        print("桌面凭据还需系统的 secret-tool 和 Secret Service。请先补齐这两项。")
    print("桌面账号状态（未联网验证）", "，".join(
        label + ("已保存" if configured(key) else "待配置")
        for key, label in (("yunxiao", "云效"), ("gitlab", "GitLab"), ("jenkins", "Jenkins"))))
    print("首次配置或更换账号时，请本人在终端运行以下命令，按需选择服务。请勿把 Token 发到聊天里。")
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser()
    bundle = home / "plugins" / "cache" / MARKET / NAME / version
    command = [sys.executable, str(bundle / "scripts" / "configure_token.py")]
    if os.name == "nt":
        print("& " + " ".join("'" + part.replace("'", "''") + "'" for part in command))
    else:
        print(shlex.join(command))
    return 1 if args.check and not access_ok else 0


if __name__ == "__main__":
    sys.exit(main())
