"""Install one explicitly confirmed release into the registered DevAssist marketplace."""
from pathlib import Path
import os
import shutil
import sys
import tempfile

from .integrity import compare_builds, inspect_build
from .plugin_update import (BRANCH, MANIFEST, NAME, REPO, URL, UpdateError, git, installed,
                            manifest_version, public_url, run, tip)


def _checkout(root, expected):
    if (Path(git(root, "rev-parse", "--show-toplevel")).resolve() != root
            or git(root, "branch", "--show-current") != BRANCH
            or git(root, "rev-parse", "HEAD") != expected):
        raise UpdateError("DevAssist 必须位于默认发布分支且本地提交与安装记录一致，请先核对本地目录。")
    origins = {URL, "git@github.com:" + REPO, "ssh://git@github.com/" + REPO}
    allowed = origins | {v + ".git" for v in origins}
    if (git(root, "remote", "get-url", "--all", "origin") not in allowed
            or git(root, "config", "--get-all", "remote.origin.url") not in allowed):
        raise UpdateError("DevAssist 的 origin 与官方仓库不匹配，已停止升级。")
    if git(root, "status", "--porcelain", "--untracked-files=normal"):
        raise UpdateError("DevAssist 目录有本地修改或未跟踪文件，已保留，请先处理后再升级。")
    gitdir = Path(git(root, "rev-parse", "--absolute-git-dir"))
    if any((gitdir/name).exists() for name in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD",
                                              "rebase-merge", "rebase-apply", "sequencer", "index.lock")):
        raise UpdateError("DevAssist 目录有未完成的 Git 操作，已暂停升级。")


def _installer(root, check=False):
    cmd = [sys.executable, "-I", "-B", "scripts/install.py"]
    run(cmd + (["--check"] if check else []), root, timeout=120,
        error="安装校验失败，请检查依赖、当前插件源和文件权限。" if check else "安装新版 DevAssist 失败。")


def _verify(root, sha, version):
    _installer(root, check=True)
    actual, cached = installed()
    if actual != root or cached.name != version:
        raise UpdateError("Codex 启用的插件与预期版本不一致。")
    bundle = root/"plugins"/NAME
    if (not compare_builds(bundle, cached)["matches"] or inspect_build(cached)["sourceCommit"] != sha):
        raise UpdateError("插件内容与预期提交不一致。")


def _restore(root, previous, restore):
    try:
        restore()
        _installer(root)
        _verify(root, previous["sourceCommit"], previous["version"])
    except Exception:
        raise UpdateError("升级失败，未能确认旧版已恢复。请检查 DevAssist 本地目录和安装状态，勿强制覆盖。") from None
    raise UpdateError(f"升级未通过安装或校验，已恢复并核对 DevAssist {previous['version']}。") from None


def _from_repo(root, previous, target, latest):
    original = previous["sourceCommit"]
    _checkout(root, original)
    remote = "refs/remotes/origin/" + BRANCH
    git(root, "fetch", "--no-tags", "--no-recurse-submodules", "--no-write-fetch-head",
        public_url(root), f"refs/heads/{BRANCH}:{remote}", timeout=90,
        error="获取新版失败，请检查 GitHub 连接和发布分支。")
    if (git(root, "rev-parse", remote) != target
            or manifest_version(git(root, "show", f"{target}:{MANIFEST}")) != latest):
        raise UpdateError("获取的版本与已确认目标不同，请重新检查更新。")
    git(root, "merge-base", "--is-ancestor", original, target,
        error="发布分支与本机历史已经分叉，无法快进升级。")
    _checkout(root, original)
    git(root, "merge", "--ff-only", "--no-overwrite-ignore", "--no-edit", target,
        error="无法安全快进 DevAssist，请检查本地分支和文件。", timeout=60)

    def restore():
        # Only undo the exact fast-forward performed by this operation. Never discard edits.
        _checkout(root, target)
        git(root, "reset", "--keep", original)
        _checkout(root, original)

    try:
        _checkout(root, target)
        _installer(root)
        _verify(root, target, latest)
    except (Exception, KeyboardInterrupt):
        _restore(root, previous, restore)


def _from_kit(root, previous, target, latest):
    """An extracted workshop has no git history. Replace only its generated plugin."""
    bundle = root/"plugins"/NAME
    with tempfile.TemporaryDirectory(dir=bundle.parent, prefix=".devassist-build-") as temp:
        candidate = Path(temp)/"release"
        git(root, "clone", "--quiet", "--depth=1", "--single-branch", "--branch", BRANCH, "--no-tags",
            public_url(root), str(candidate), timeout=120, error="无法下载已确认的版本，原安装保持不变。")
        if (git(candidate, "rev-parse", "HEAD") != target
                or manifest_version((candidate/MANIFEST).read_bytes()) != latest):
            raise UpdateError("下载版本与上次检查不一致，请重新确认。")
        run([sys.executable, "-I", "-B", "adapters/codex/build.py"], candidate, timeout=60,
            error="新版插件构建失败，未替换当前版本。")
        staged = candidate/"plugins"/NAME
        if (not compare_builds(candidate, staged)["matches"] or inspect_build(bundle) != previous
                or inspect_build(staged)["sourceCommit"] != target):
            raise UpdateError("新版构建或当前插件校验失败，未替换当前版本。")
        # Keep the old installation outside the temporary clone until verification completes.
        backup = Path(tempfile.mkdtemp(dir=bundle.parent, prefix=".devassist-build-"))
        saved = backup/NAME
        bundle.rename(saved)

        def restore():
            if bundle.exists():
                bundle.rename(Path(temp)/"failed")
            saved.rename(bundle)
            backup.rmdir()

        try:
            staged.rename(bundle)
            _installer(root)
            _verify(root, target, latest)
        except (Exception, KeyboardInterrupt):
            _restore(root, previous, restore)
        shutil.rmtree(backup, ignore_errors=True)


def upgrade(root, cached, target, latest):
    bundle = root/"plugins"/NAME
    if (bundle.is_symlink() or bundle.parent.is_symlink() or cached.is_symlink()
            or (root/"scripts").is_symlink() or (root/"scripts/install.py").is_symlink()):
        raise UpdateError("请先核对插件源和安装缓存目录。")
    previous = inspect_build(bundle)
    if previous["status"] != "valid" or not compare_builds(bundle, cached)["matches"]:
        raise UpdateError("当前构建和安装记录不一致，请先核对本机安装。")
    source = (root/MANIFEST).is_file()
    if source:
        _checkout(root, previous["sourceCommit"])
        if not compare_builds(root, bundle)["matches"]:
            raise UpdateError("本地源码与已安装版本不一致，未执行升级。")
    elif (root/".git").exists() or not (bundle/".generated-by-codex-build").is_file():
        raise UpdateError("未识别到 DevAssist 源码或练习包，请先核对安装来源。")
    _installer(root, check=True)
    if tip() != target:
        raise UpdateError("发布提交已变化，请重新检查并确认目标版本。")
    if source:
        _from_repo(root, previous, target, latest)
    else:
        _from_kit(root, previous, target, latest)
