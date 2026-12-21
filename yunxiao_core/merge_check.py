"""Read-only preflight for merging a feature into the sprint's registered test branch."""

import argparse
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from .cli_io import redact, safe_json
from .gitlab_context import COMMIT_ID, gitlab_remote_project, run_git


COMMIT_LIMIT = 50
FILE_LIMIT = 200


def _run(repo, *args, timeout=30):
    return run_git("-C", str(repo), "-c", "core.hooksPath=/dev/null", *args, timeout=timeout, isolated=True)


def _git(repo, *args, timeout=30):
    result = _run(repo, *args, timeout=timeout)
    if result.returncode:
        # Git errors and remote URLs can contain credentials.
        raise RuntimeError(f"Git {args[0]} 失败，请核对仓库、历史完整性及 origin 读取权限。")
    return result.stdout


def _validate(repo, names):
    for name in names:
        if (not name or name == "HEAD" or name.startswith(("-", "refs/"))
                or _run(repo, "check-ref-format", f"refs/heads/{name}").returncode):
            raise ValueError("请填写有效的短分支名。")
    if len(set(names)) != len(names):
        raise ValueError("主干、源分支和目标分支必须互不相同。")


def _remote_heads(repo, names, *, optional=()):
    refs = {f"refs/heads/{name}": name for name in names}
    output = _git(repo, "ls-remote", "--heads", "--", "origin", *refs)
    heads = {}
    for line in output.splitlines():
        sha, _, ref = line.partition("\t")
        if ref in refs and COMMIT_ID.fullmatch(sha):
            heads[refs[ref]] = sha
    missing = [name for name in names if name not in heads and name not in optional]
    if missing:
        raise RuntimeError("origin 缺少远端分支 " + "、".join(missing) + "，请核对分支和推送状态。")
    return heads


def _local_feature(repo, branch):
    result = _run(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")
    if result.returncode == 1:
        return None
    if result.returncode or not COMMIT_ID.fullmatch(result.stdout.strip()):
        raise RuntimeError("无法核对本地功能分支。")
    return result.stdout.strip()


def _prepare(repo, scratch, remote, heads):
    """Borrow existing objects read-only. Fetch missing history into the temporary object store."""
    fmt = _git(repo, "rev-parse", "--show-object-format").strip()
    _git(scratch, "init", "--bare", "--quiet", f"--object-format={fmt}")
    if _git(repo, "rev-parse", "--is-shallow-repository").strip() == "false":
        objects = _git(repo, "rev-parse", "--path-format=absolute", "--git-path", "objects").rstrip("\n")
        if "\n" not in objects and "\r" not in objects:
            (scratch / "objects/info/alternates").write_text(objects + "\n", encoding="utf-8")
            if all(_run(scratch, "cat-file", "-e", sha + "^{commit}").returncode == 0 for sha in heads.values()):
                return
    if ":" not in remote and not Path(remote).is_absolute():
        remote = str((repo / remote).resolve())
    # A separate bare repository does not inherit core.sshCommand from the checkout.
    ssh = _run(repo, "config", "--get", "core.sshCommand")
    fetch = run_git("-C", str(scratch), "-c", "core.hooksPath=/dev/null", "fetch", "--quiet",
                    "--no-tags", "--no-recurse-submodules", "--", remote,
                    *(f"refs/heads/{name}" for name in heads), timeout=120, isolated=True,
                    ssh_command=ssh.stdout.rstrip("\n") if ssh.returncode == 0 else None)
    if fetch.returncode:
        raise RuntimeError("Git fetch 失败，请核对仓库、历史完整性及 origin 读取权限。")
    if _git(scratch, "rev-parse", "--is-shallow-repository").strip() != "false":
        raise RuntimeError("远端历史不完整，无法判断合入基线。")


def _bases(repo, left, right):
    result = _run(repo, "merge-base", "--all", left, right)
    if result.returncode or not result.stdout.strip():
        raise RuntimeError("分支没有可核实的共同祖先，请检查仓库及提交历史。")
    return result.stdout.splitlines()


def _files(paths, full):
    unique = sorted(set(path for path in paths if path))
    return {"files": unique if full else unique[:FILE_LIMIT], "filesTruncated": not full and len(unique) > FILE_LIMIT}


def _changes(repo, tips, exclude, full):
    """Report the exact size of a reachability difference, with bounded evidence."""
    revisions = [*tips, *("^" + sha for sha in exclude)]
    count = int(_git(repo, "rev-list", "--count", *revisions, "--"))
    commits, paths = [], []
    if count:
        options = ["log", "-z", "--topo-order"]
        if not full:
            options.append(f"--max-count={COMMIT_LIMIT}")
        fields = _git(repo, *options, "--format=%H%x00%s", *revisions, "--").split("\0")
        commits = [{"sha": sha, "subject": title} for sha, title in zip(fields[0::2], fields[1::2])]
        paths = _git(repo, *options, "--format=", "--name-only", "--diff-merges=first-parent",
                     "--no-renames", *revisions, "--").split("\0")
    return {"count": count, "commits": commits, "truncated": count > len(commits), **_files(paths, full)}


def _simulate(repo, test, source, full):
    # The exit status also detects conflicts that have no individual conflicted file.
    result = _run(repo, "merge-tree", "--write-tree", "--name-only", "--no-messages", "-z", test, source)
    tree, *paths = result.stdout.split("\0")
    if result.returncode not in (0, 1) or not COMMIT_ID.fullmatch(tree):
        raise RuntimeError("无法模拟合并，请检查提交历史和 Git 2.38+ 的 merge-tree 支持。")
    if result.returncode == 1:
        return {"conflict": True, "conflictFiles": sorted(set(filter(None, paths)))}
    changed = _git(repo, "diff", "--no-ext-diff", "--no-textconv", "--name-only", "--no-renames",
                   "-z", test, tree, "--").split("\0")
    return {"conflict": False, "conflictFiles": [], "tree": tree, **_files(changed, full)}


def _decision(data):
    missing = data["behindBaseline"]
    if data["merge"]["conflict"]:
        return "blocked", "功能分支合入测试分支存在冲突，暂停合入。"
    if missing["test"] and missing["feature"]:
        if data["baselineMerge"]["conflict"]:
            return "blocked", "两分支均落后，基线同步到测试分支也有冲突，请先核对冲突。"
        return "blocked", "两分支均落后，先按授权将基线同步到测试分支，再重新预检。"
    if data.get("beyondBaseline", {}).get("count"):
        return "review", "存在超出迭代固定基线的主干提交，先核对允许纳入的范围。"
    if missing["test"]:
        return "review", "功能分支将额外带入主干变更，先核对 extraMain，再按授权同步测试分支并重新预检。"
    if not data["incoming"]["count"]:
        return "already_merged", "测试分支已包含功能分支提交，无需重复合入。"
    if data["incoming"]["truncated"] or data["incoming"]["filesTruncated"] or data["merge"]["filesTruncated"]:
        return "review", "待合入变更列表已截断，请用 --full 重新预检并核对完整差异。"
    if missing["feature"]:
        return "ready", "测试分支已包含基线，功能分支无需强制同步。核对模拟合并结果并验证集成测试后再合入。"
    return "ready", "基线和冲突检查通过。核对变更范围、授权和测试证据后再合入。"


def _analyse(repo, main, feature, test, baseline, full):
    common_feature = _bases(repo, main, feature)
    common_test = _bases(repo, main, test)
    _bases(repo, feature, test)
    base = main if baseline is None else baseline
    if baseline is not None and (not COMMIT_ID.fullmatch(base) or len(base) != len(main)
                                 or _git(repo, "cat-file", "-t", base).strip() != "commit"
                                 or _run(repo, "merge-base", "--is-ancestor", base, main).returncode):
        raise ValueError("迭代基线必须是远端主干历史中的完整提交 SHA。")

    branches = {"feature": feature, "test": test}
    missing = {key: _changes(repo, [main], [tip], full) for key, tip in branches.items()}
    behind = {key: value["count"] for key, value in missing.items()}
    required = behind if base == main else {
        key: int(_git(repo, "rev-list", "--count", base, "^" + tip, "--"))
        for key, tip in branches.items()
    }
    data = {
        "baseline": {"sha": base, "pinned": bool(baseline)},
        "behindMain": behind, "behindBaseline": required, "missingMain": missing,
        "incoming": _changes(repo, [feature], [test], full),
        # (ancestors(main) intersect ancestors(feature)) minus ancestors(test).
        "extraMain": _changes(repo, common_feature, [test], full),
        "merge": _simulate(repo, test, feature, full),
    }
    if baseline:
        data["beyondBaseline"] = _changes(repo, sorted(set(common_feature + common_test)), [base], full)
    if required["feature"] and required["test"]:
        data["baselineMerge"] = _simulate(repo, test, base, full)
    return data


def check_merge(checkout, test, feature=None, *, main="main", baseline=None, project=None, full=False):
    """Check exact remote heads twice and never change the user's refs, index or files."""
    report = {"ok": False, "status": "unknown"}
    try:
        repo = Path(checkout).expanduser().resolve()
        remote = _git(repo, "remote", "get-url", "origin").strip()
        if not remote or (project is not None and gitlab_remote_project(remote) != project):
            raise ValueError("checkout 的 origin 与迭代登记仓库不一致。")
        use_current = feature is None
        if use_current:
            feature = _git(repo, "symbolic-ref", "--quiet", "--short", "HEAD").strip()
        names = [main, feature, test]
        _validate(repo, names)
        heads = _remote_heads(repo, names)
        report["heads"] = {key: {"branch": name, "sha": heads[name]}
                           for key, name in zip(("main", "feature", "test"), names)}
        local = _local_feature(repo, feature)
        if local and local != heads[feature]:
            raise RuntimeError("本地功能分支与 origin 提交不同，请先确认实际要合入的提交并重新预检。")
        with TemporaryDirectory(prefix="yunxiao-merge-") as tmp:
            scratch = Path(tmp)
            _prepare(repo, scratch, remote, heads)
            report.update(_analyse(scratch, heads[main], heads[feature], heads[test], baseline, full))
        if (_remote_heads(repo, names) != heads or _local_feature(repo, feature) != local
                or (use_current and _git(repo, "symbolic-ref", "--quiet", "--short", "HEAD").strip() != feature)
                or _git(repo, "remote", "get-url", "origin").strip() != remote):
            raise RuntimeError("预检期间分支或远端已变化，请重新预检。")
        report["status"], report["message"] = _decision(report)
        report["ok"] = report["status"] == "ready"
    except (ValueError, RuntimeError) as error:
        report["message"] = str(error)
    except (OSError, subprocess.TimeoutExpired):
        report["message"] = "无法执行 Git 或预检超时，请检查仓库、网络和读取权限。"
    return report


def add_branch_arguments(parser, *, delivery=False):
    parser.add_argument("--checkout", default=".", help="含 origin 的本地仓库，默认当前目录")
    parser.add_argument("--feature", required=delivery, help="功能分支短名" if delivery else "功能分支短名，默认当前分支")
    parser.add_argument("--test", required=True, help="迭代登记的测试分支短名")
    parser.add_argument("--main", default="main", help="主干分支短名")
    parser.add_argument("--baseline", help="明确约定的迭代基线完整 SHA，默认使用远端最新主干")
    parser.add_argument("--project", required=delivery, help="核对 origin 是否为登记的 GitLab 路径，如 group/app")
    parser.add_argument("--full", action="store_true", help="读取并列出全部变更提交和文件")


def main(argv=None, *, prog=None):
    parser = argparse.ArgumentParser(prog=prog, description="只读检查功能分支合入迭代测试分支的基线和冲突",
                                     allow_abbrev=False)
    add_branch_arguments(parser)
    report = check_merge(**vars(parser.parse_args(argv)))
    print(safe_json(report, redact))
    return 0 if report["ok"] else 1
