"""Find work-item commits in the history of a verified GitLab branch."""

from dataclasses import dataclass
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from urllib.parse import quote, urlencode

from .cli_io import record_list
from .gitlab_context import COMMIT_ID, git_remotes, gitlab_get, gitlab_remote_project, run_git


HISTORY_LIMIT = 300
WORK_ITEM_TOKEN = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z][A-Za-z0-9_]*-[0-9]+(?![A-Za-z0-9_])")


@dataclass(frozen=True)
class Commit:
    id: str
    parents: tuple
    message: str


def checkout_project(checkout):
    result = run_git("-C", str(checkout), "remote", "get-url", "origin")
    return None if result.returncode else gitlab_remote_project(result.stdout.strip())


def git_history(checkout, tip):
    if not COMMIT_ID.fullmatch(tip):
        return []
    result = run_git(
        "-C", str(checkout), "log", "-z", "--topo-order", "-n", str(HISTORY_LIMIT), "--format=%H%x00%P%x00%B",
        tip, "--", timeout=30,
    )
    if result.returncode:
        return []
    fields = result.stdout.removesuffix("\0").split("\0")
    if len(fields) % 3:
        return []
    commits = [Commit(commit, tuple(parents.split()), message) for commit, parents, message in
               zip(fields[0::3], fields[1::3], fields[2::3])]
    return commits if commits and commits[0].id == tip else []


def api_history(project, tip):
    records = []
    endpoint = f"projects/{quote(project, safe='')}/repository/commits"
    for page in range(1, HISTORY_LIMIT // 100 + 1):
        query = urlencode({"ref_name": tip, "order": "topo", "page": page, "per_page": 100})
        context = f"GitLab 仓库 {project} 的提交历史"
        rows = record_list(gitlab_get(f"{endpoint}?{query}", context), context)
        records.extend(Commit(row["id"], tuple(row.get("parent_ids") or []), row.get("message") or "") for row in rows)
        if len(rows) < 100:
            break
    return records if records and records[0].id == tip else []


def branch_history(project, branch, head, checkouts):
    """Read the verified tip from a matching checkout, API, or temporary bare repository."""
    for checkout in dict.fromkeys([*checkouts, Path.cwd()]):
        try:
            if checkout_project(checkout) == project:
                commits = git_history(checkout, head.commit)
                if commits:
                    return head.commit, commits, "local_git"
        except (OSError, ValueError, subprocess.TimeoutExpired):
            continue

    if head.source == "glab" and COMMIT_ID.fullmatch(head.commit):
        try:
            commits = api_history(project, head.commit)
            if commits:
                return head.commit, commits, "gitlab_api"
        except (RuntimeError, KeyError, TypeError):
            pass

    try:
        with TemporaryDirectory(prefix="yunxiao-git-history-") as checkout:
            if run_git("init", "--bare", "--quiet", checkout).returncode != 0:
                raise RuntimeError(f"Git 无法为 {project} 初始化临时仓库。")
            for remote in dict.fromkeys([head.remote, *git_remotes(project)]):
                if not remote:
                    continue
                result = run_git(
                    "-C", checkout, "fetch", "--quiet", "--no-tags", "--no-recurse-submodules",
                    f"--depth={HISTORY_LIMIT}", "--filter=tree:0", "--", remote, f"refs/heads/{branch}", timeout=35,
                )
                if result.returncode == 0:
                    tip = run_git("-C", checkout, "rev-parse", "--verify", "FETCH_HEAD").stdout.strip()
                    commits = git_history(checkout, tip)
                    if commits:
                        return tip, commits, "remote_git"
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError(f"已核对 {project}@{branch} 的分支头，读取提交历史失败。") from error
    raise RuntimeError(f"已核对 {project}@{branch} 的分支头，当前 Git 凭据未能读取其提交历史。")


def workitem_merges(tip, commits, numbers):
    """Associate a matching change with the first-parent commit that introduced it."""
    records = {commit.id: commit for commit in commits}
    mainline = []
    cursor = records.get(tip)
    while cursor:
        mainline.append(cursor)
        cursor = records.get(cursor.parents[0]) if cursor.parents else None

    visited = set()
    evidence = {}
    for integration in reversed(mainline):
        pending = [integration.id]
        while pending:
            sha = pending.pop()
            if sha in visited or sha not in records:
                continue
            visited.add(sha)
            commit = records[sha]
            pending.extend(commit.parents)
            for match in WORK_ITEM_TOKEN.findall(commit.message):
                number = match.casefold()
                if number not in numbers:
                    continue
                is_change = len(commit.parents) < 2
                previous = evidence.get(number)
                if previous is None or (is_change and not previous["matchedChange"]):
                    evidence[number] = {
                        "integrationCommit": integration.id, "matchedCommit": sha, "matchedChange": is_change,
                    }
    return evidence
