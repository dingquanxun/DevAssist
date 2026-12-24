"""Read the official release tip. An update check never fetches into a checkout or runs release code."""
import argparse
from contextlib import contextmanager
from datetime import date
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from urllib.request import Request, build_opener

from .desktop_auth import CREDENTIAL_VARIABLES
from .service_http import DirectRequests

ROOT = Path(__file__).resolve().parents[1]
MARKET = "devassist-local"
NAME = "devassist"
PLUGIN = NAME + "@" + MARKET
REPO = "dingquanxun/DevAssist"
URL = "https://github.com/" + REPO
BRANCH = "publish-yunxiao-plugin"
MANIFEST = "adapters/codex/plugin.json"
NOTES = "skills/update/references/releases.md"
SHA = re.compile("[0-9a-f]{40}")
VERSION = re.compile(r"(?:0|[1-9][0-9]{0,7})(?:\.(?:0|[1-9][0-9]{0,7})){2}")


class UpdateError(RuntimeError):
    pass


def home():
    return Path(os.environ.get("CODEX_HOME") or Path.home()/".codex").expanduser().resolve()


def cache():
    return home()/"plugins/cache"/MARKET/NAME


def _version(value):
    if not isinstance(value, str) or not VERSION.fullmatch(value):
        raise UpdateError("DevAssist 版本号无效，请核对插件来源。")
    return tuple(map(int, value.split(".")))


def manifest_version(data):
    obj = json.loads(data)
    if not isinstance(obj, dict) or obj.get("name") != NAME:
        raise UpdateError("无法确认 DevAssist 插件标识。")
    _version(obj.get("version"))
    return obj["version"]


def run(args, cwd, *, error, timeout=30):
    # Never inherit a business checkout's GIT_DIR, index, injected config, or application tokens.
    env = {k: v for k, v in os.environ.items()
           if k not in CREDENTIAL_VARIABLES and not k.startswith(("GIT_", "PYTHON"))
           and k not in ("GH_TOKEN", "GITHUB_TOKEN")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_LFS_SKIP_SMUDGE="1")
    try:
        result = subprocess.run(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=timeout, check=True)
        return result.stdout.decode("utf-8").strip()
    except (OSError, UnicodeError, subprocess.SubprocessError):
        raise UpdateError(error) from None


def git(root, *args, error="无法核对 DevAssist 仓库状态。", timeout=15):
    return run(["git", "-c", "core.hooksPath=" + os.devnull, "-c", "credential.helper=",
                "-c", "http.followRedirects=false", *args], root, error=error, timeout=timeout)


def public_url(root):
    url = URL + ".git"
    if git(root, "ls-remote", "--get-url", url) != url:
        raise UpdateError("Git 配置重写了 DevAssist 官方地址，请核对后再检查更新。")
    return url


def installed():
    raw = run(["codex", "plugin", "list", "--marketplace", MARKET, "--json"], home(),
              error="无法查询 Codex 插件，请检查 Codex CLI 和本地插件源。")
    obj = json.loads(raw)
    rows = [r for r in obj.get("installed", []) if r.get("pluginId") == PLUGIN]
    if len(rows) != 1 or not rows[0].get("installed") or not rows[0].get("enabled"):
        raise UpdateError("请先用安装脚本安装并启用 DevAssist。")
    row = rows[0]
    src = row.get("marketplaceSource") or {}
    root = Path(src.get("source") or "")
    package = Path((row.get("source") or {}).get("path") or "")
    if (src.get("sourceType") != "local" or not root.is_absolute() or not package.is_absolute()
            or package.resolve() != root.resolve()/"plugins"/NAME):
        raise UpdateError("请核对 devassist-local 已注册的本地目录。")
    _version(row.get("version"))
    return root.resolve(), cache()/row["version"]


def local(bundle):
    version = manifest_version((bundle/"plugin.json").read_bytes())
    meta = json.loads((bundle/"build-info.json").read_bytes())
    commit = meta.get("sourceCommit")
    if (bundle.name != version or meta.get("version") != version
            or (commit is not None and not SHA.fullmatch(commit))):
        raise UpdateError("安装版本与构建记录不一致，请运行安装脚本检查。")
    return version, commit


def tip(timeout=10):
    error = "暂时无法核实 GitHub 发布分支，请稍后重试。"
    # Use a fixed public endpoint, independent of the user's active git repository.
    refs = git(home(), "ls-remote", "--symref", public_url(home()), "HEAD", timeout=timeout, error=error)
    lines = refs.splitlines()
    if len(lines) != 2 or lines[0] != f"ref: refs/heads/{BRANCH}\tHEAD":
        raise UpdateError(error)
    sha, _, ref = lines[1].partition("\t")
    if ref != "HEAD" or not SHA.fullmatch(sha):
        raise UpdateError(error)
    return sha


def _read_release(sha, path, timeout):
    if not SHA.fullmatch(sha) or path not in (MANIFEST, NOTES):
        raise UpdateError("更新信息无效。")
    req = Request(f"https://raw.githubusercontent.com/{REPO}/{sha}/{path}",
                  headers={"User-Agent": "DevAssist"})
    try:
        with build_opener(DirectRequests()).open(req, timeout=timeout) as response:
            data = response.read(128 * 1024 + 1)
        if len(data) <= 128 * 1024:
            return data.decode("utf-8")
    except (OSError, HTTPException, UnicodeError):
        pass
    raise UpdateError("暂时无法读取已核对提交的版本信息，请稍后重试。")


@contextmanager
def _state(*, automatic=False):
    # A single writer also serializes different Codex windows and simultaneous upgrade requests.
    folder = home()/"devassist"
    path = folder/"updates.sqlite3"
    if folder.is_symlink() or path.is_symlink():
        raise UpdateError("更新记录目录或文件不可为符号链接。")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not path.exists():
        path.touch(mode=0o600, exist_ok=True)
    db = sqlite3.connect(path, timeout=0 if automatic else 12)
    db.row_factory = sqlite3.Row
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS checks (
                id INTEGER PRIMARY KEY CHECK(id=1), day TEXT, version TEXT, installed TEXT,
                latest TEXT, target TEXT)""")
            yield db
    finally:
        db.close()


def _check(db, bundle, automatic=False):
    today = date.today().isoformat()
    if automatic and db.execute("SELECT 1 FROM checks WHERE day=?", (today,)).fetchone():
        return None
    version, current = local(bundle)
    try:
        timeout = 5 if automatic else 12
        target = tip(timeout)
        latest = version if target == current else manifest_version(_read_release(target, MANIFEST, timeout))
    except (UpdateError, ValueError, TypeError, OSError, RecursionError):
        if not automatic:
            raise
        # A bad network day must not cause a request for every prompt. A manual check can always retry.
        db.execute("INSERT INTO checks(id,day) VALUES(1,?) ON CONFLICT(id) DO UPDATE SET day=excluded.day",
                   (today,))
        return None
    old, new = _version(version), _version(latest)
    status = "current" if new == old else ("available" if new > old else "ahead")
    db.execute("INSERT OR REPLACE INTO checks VALUES(1,?,?,?,?,?)", (today, version, current, latest, target))
    return {"status": status,
            "installedVersion": version, "installedCommit": current, "latestVersion": latest,
            "targetCommit": target, "release": f"{URL}/commit/{target}"}


def daily():
    """Only official installed copies participate. Source trees and unpacked kits stay offline."""
    if ROOT.parent != cache():
        return None
    with _state(automatic=True) as db:
        result = _check(db, ROOT, automatic=True)
    if result and result["status"] == "available":
        return (f"DevAssist {result['installedVersion']} 可升级到 {result['latestVersion']}"
                f"（{result['targetCommit'][:8]}）。说“查看 DevAssist 更新内容”或“确认升级 DevAssist”即可。")


def notify_on_use(command, args):
    """Fallback for installations without trusted hooks. Keep offline operations and stdout clean."""
    if command not in {"workitem", "devops", "agent-start", "sprint-query", "sprint-items",
                       "sprint-setup", "gitlab-mr", "jenkins-build", "closeout", "effort", "release-mr"}:
        return
    if any(arg in ("-h", "--help") for arg in args):
        return
    try:
        message = daily()
        if message:
            print(message, file=sys.stderr)
    except Exception:
        pass  # Optional release checks must not change the outcome of a work operation.


def _changes(result, bundle):
    newer = result["status"] == "available"
    try:
        text = (_read_release(result["targetCommit"], NOTES, 10) if newer
                else (bundle/NOTES).read_text(encoding="utf-8"))
        sections = []
        for part in re.split(r"(?m)^## ", text)[1:]:
            number, _, description = part.partition("\n")
            if not VERSION.fullmatch(number):
                continue
            if (newer and _version(result["installedVersion"]) < _version(number) <= _version(result["latestVersion"])
                    or not newer and number == result["installedVersion"]):
                sections.append({"version": number, "notes": description.strip()[:1200]})
        result["changes"] = sections[:10]
    except (UpdateError, OSError, ValueError):
        result["changes"] = []
    if not result["changes"]:
        result["note"] = "未取得版本说明，可查看发布提交。"


def execute(action, confirm=None):
    root, bundle = installed()
    if action in ("check", "changes"):
        with _state() as db:
            result = _check(db, bundle)
        if action == "changes":
            _changes(result, bundle)
        return result
    if action not in ("pending", "apply"):
        raise UpdateError("未知更新操作。")
    with _state() as db:
        row = db.execute("SELECT * FROM checks").fetchone()
        version, current = local(bundle)
        if (not row or row["version"] != version or row["installed"] != current
                or not row["latest"] or _version(row["latest"]) <= _version(version)
                or not SHA.fullmatch(row["target"])):
            raise UpdateError("没有适用的待确认更新，请先检查更新。")
        target = row["target"]
        if action == "pending":
            return {"status": "available", "installedVersion": version, "latestVersion": row["latest"],
                    "targetCommit": target}
        if not confirm or confirm != target:
            raise UpdateError("确认的提交与上次检查不一致，请重新检查更新。")
        from .plugin_upgrade import upgrade
        upgrade(root, bundle, target, row["latest"])
        db.execute("INSERT OR REPLACE INTO checks VALUES(1,?,?,?,?,?)",
                   (date.today().isoformat(), row["latest"], target, row["latest"], target))
        return {"status": "upgraded", "previousVersion": version, "installedVersion": row["latest"],
                "installedCommit": target, "message": "DevAssist 已升级并校验通过。请在新对话使用新版。"}


def main(argv=None, *, prog=None):
    parser = argparse.ArgumentParser(prog=prog, description="检查 DevAssist 版本、查看更新内容或安装已确认的版本")
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("check", help="立即检查 GitHub，不安装")
    actions.add_parser("changes", help="查看可用更新或当前版本的说明")
    actions.add_parser("pending", help="离线查看待确认的版本和提交")
    apply = actions.add_parser("apply", help="只升级到用户确认的目标提交")
    apply.add_argument("--confirm", required=True, metavar="SHA", help="上次检查返回的完整 targetCommit")
    args = parser.parse_args(argv)
    try:
        print(json.dumps(execute(args.action, getattr(args, "confirm", None)), ensure_ascii=False, indent=2))
    except UpdateError as exc:
        print(exc, file=sys.stderr)
        return 1
    except sqlite3.OperationalError:
        print("更新检查正在进行或本机记录不可用，请稍后重试。", file=sys.stderr)
        return 1
    except (ValueError, TypeError, KeyError, AttributeError, OSError, sqlite3.Error, RecursionError):
        print("无法核对 DevAssist 更新信息，请检查本机安装和文件权限。", file=sys.stderr)
        return 1
    return 0
