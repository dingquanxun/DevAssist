"""Publish one feature or merge it into the registered test branch using the user's Git."""

import argparse
from contextlib import contextmanager
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from . import merge_check as mc
from .cli_io import redact, safe_json
from .gitlab_context import COMMIT_ID, gitlab_remote_project, run_git
from .sprint_branches import PROJECT_PATH


PRODUCTION = re.compile(r"(?:prod(?:uction)?|release)(?:$|[-/_.0-9])", re.I)
TEST = re.compile(r"test(?:$|[-/_.0-9])", re.I)


def check_origin(repo, project, *, push=False):
    """Validate the effective URLs after Git has resolved insteadOf and pushInsteadOf."""
    if not PROJECT_PATH.fullmatch(project) or any(p in (".", "..", "-") for p in project.split("/")):
        raise ValueError("请指定迭代登记的 GitLab 项目路径，如 group/app。")
    urls = mc._git(repo, "remote", "get-url", "--all", "origin").splitlines()
    if len(urls) != 1 or gitlab_remote_project(urls[0]) != project:
        raise ValueError("origin 与登记的 GitLab 项目不一致或地址不唯一。")
    if push:
        targets = mc._git(repo, "remote", "get-url", "--push", "--all", "origin").splitlines()
        if targets != urls:
            raise ValueError("origin 推送地址与读取地址不同或有多个推送目标，已暂停。")
    return urls[0]


def _write(repo, *args):
    # Actual merges and pushes must run the user's hooks, unlike the read-only preflight.
    proc = run_git("-C", str(repo), *args, timeout=120, isolated=True)
    if proc.returncode:
        # Git and hook output can contain URLs, credentials or arbitrary server messages.
        raise RuntimeError("本机 Git 操作失败，请核对权限、仓库钩子和远端分支状态。")


def _push(repo, project, branch, sha, expected):
    check_origin(repo, project, push=True)
    actual = mc._remote_heads(repo, list(expected), optional=(branch,))
    if any(actual.get(name) != sha_before for name, sha_before in expected.items()):
        raise RuntimeError("推送前分支已变化，请重新核对。")
    # Push only this commit, without inheriting mirror, tag, submodule or GitLab push options.
    _write(repo, "-c", "remote.origin.mirror=false", "-c", "push.pushOption=",
           "push", "--no-follow-tags", "--recurse-submodules=no", "--porcelain",
           "--", "origin", f"{sha}:refs/heads/{branch}")
    if mc._remote_heads(repo, [branch])[branch] != sha:
        raise RuntimeError("推送后远端提交与预期不同，请核对远端记录。")


def _publish(repo, project, feature, sha):
    current = mc._git(repo, "symbolic-ref", "--quiet", "HEAD").strip()
    if (current != f"refs/heads/{feature}" or not COMMIT_ID.fullmatch(sha)
            or mc._local_feature(repo, feature) != sha):
        raise ValueError("当前功能分支与指定的完整提交 SHA 不一致。")
    before = mc._remote_heads(repo, [feature], optional=(feature,))
    already = before.get(feature) == sha
    if not already:
        _push(repo, project, feature, sha, {feature: before.get(feature)})
    return {"ok": True, "status": "up_to_date" if already else "feature_pushed",
            "branch": feature, "sha": sha, "previous": before.get(feature)}


@contextmanager
def _temporary_checkout(repo, base):
    with TemporaryDirectory(prefix="devassist-test-") as temp:
        path = Path(temp) / "merge"
        try:
            _write(repo, "worktree", "add", "--detach", "--quiet", str(path), base)
            yield path
        finally:
            if path.exists():
                _write(repo, "worktree", "remove", "--force", str(path))


def _integrate(repo, project, feature, test, main, baseline, full, expected):
    report = mc.check_merge(repo, test, feature, main=main, baseline=baseline, project=project, full=full)
    if report["status"] == "already_merged":
        return {**report, "ok": True}
    if not report["ok"] or report["status"] != "ready":
        return report
    heads = [report["heads"][role]["sha"] for role in ("feature", "test", "main")]
    if heads != list(expected):
        raise RuntimeError("预检后分支已变化，请重新核对三条分支和测试结果。")
    source, target, trunk = heads
    if any(mc._run(repo, "cat-file", "-e", sha + "^{commit}").returncode for sha in (source, target)):
        _write(repo, "fetch", "--no-tags", "--no-recurse-submodules", "--no-write-fetch-head",
               "--refmap=", "--", "origin", source, target)
    with _temporary_checkout(repo, target) as work:
        message = f"Merge branch '{feature}' into '{test}'"
        _write(work, "merge", "--no-ff", "--no-edit", "-m", message, source)
        commit, tree, *parents = mc._git(work, "log", "-1", "--format=%H %T %P", "HEAD").split()
        if parents != [target, source] or tree != report["merge"]["tree"]:
            raise RuntimeError("实际合入的父提交或文件树与预检不一致，未推送。")
        _push(work, project, test, commit, {feature: source, test: target, main: trunk})
    return {"ok": True, "status": "test_pushed", "branch": test, "sha": commit,
            "tree": tree, "parents": parents, "heads": report["heads"]}


def deliver(checkout, project, feature, test, main="main", baseline=None, full=False,
            push_feature=None, merge_test=None):
    if push_feature is None and merge_test is None:
        return mc.check_merge(checkout, test, feature, main=main, baseline=baseline, project=project, full=full)
    if push_feature is not None and merge_test is not None:
        raise ValueError("推送功能分支和合入测试分支需要分别执行。")
    repo = Path(checkout).expanduser().resolve()
    mc._validate(repo, [feature, test, main])
    if (not TEST.match(test) or TEST.match(feature) or PRODUCTION.match(feature)
            or feature.casefold() in ("main", "master")):
        raise ValueError("只允许推送功能分支或合入登记的 test 分支，禁止直接推送主干和生产分支。")
    check_origin(repo, project, push=True)
    if push_feature is not None:
        return _publish(repo, project, feature, push_feature)
    return _integrate(repo, project, feature, test, main, baseline, full, merge_test)


def main(argv=None, *, prog=None):
    parser = argparse.ArgumentParser(prog=prog, description="本机 Git 交付，默认只执行合入预检", allow_abbrev=False)
    mc.add_branch_arguments(parser, delivery=True)
    write = parser.add_mutually_exclusive_group()
    write.add_argument("--push-feature", metavar="SHA", help="推送当前功能分支的指定完整 SHA")
    write.add_argument("--merge-test", nargs=3, metavar=("FEATURE_SHA", "TEST_SHA", "MAIN_SHA"),
                       help="按已核对的三条完整 SHA 合入并推送测试分支")
    try:
        result = deliver(**vars(parser.parse_args(argv)))
    except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as error:
        reason = str(error) if isinstance(error, (RuntimeError, ValueError)) else "Git 操作未完成或超时。"
        result = {"ok": False, "status": "unknown", "message": reason + " 请先回读远端，再决定是否重试。"}
    print(safe_json(result, redact))
    return 0 if result["ok"] else 1
