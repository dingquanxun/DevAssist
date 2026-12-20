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

    if head.source in ("glab", "gitlab_api") and COMMIT_ID.fullmatch(head.commit):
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


def collect_history(tip, commits, numbers):
    """Group matches by first-parent introduction, oldest to newest in the scan window."""
    targets = {n.strip().lower() for n in numbers if isinstance(n, str) and n.strip()}
    if not targets or not commits:
        return {}

    commit_map = {c.id: c for c in commits}
    order_index = {c.id: idx for idx, c in enumerate(commits)}
    if tip not in commit_map:
        return {}

    first_parent_chain = []
    seen_chain = set()
    curr = tip
    while curr is not None and curr in commit_map and curr not in seen_chain:
        first_parent_chain.append(curr)
        seen_chain.add(curr)
        parents = commit_map[curr].parents
        curr = parents[0] if parents else None

    visited = set()
    results = {}

    for integration_id in reversed(first_parent_chain):
        reachable = []
        stack = [integration_id]
        while stack:
            cid = stack.pop()
            if cid in visited or cid not in commit_map:
                continue
            visited.add(cid)
            reachable.append(cid)
            for parent_id in commit_map[cid].parents:
                if parent_id in commit_map and parent_id not in visited:
                    stack.append(parent_id)

        reachable.sort(key=lambda cid: order_index[cid], reverse=True)
        for cid in reachable:
            commit = commit_map[cid]
            matched_nums = {
                m.group(0).lower()
                for m in WORK_ITEM_TOKEN.finditer(commit.message or "")
                if m.group(0).lower() in targets
            }
            if not matched_nums:
                continue
            is_change = len(commit.parents) <= 1
            for num in sorted(matched_nums):
                results.setdefault(num, []).append(
                    {
                        "integrationCommit": integration_id,
                        "matchedCommit": cid,
                        "matchedChange": is_change,
                    }
                )

    return results


def workitem_merges(tip, commits, numbers, mode="first"):
    """Prefer a change over a merge message for the legacy single-hit result."""
    history = collect_history(tip, commits, numbers)
    if mode == "all":
        return history
    if mode not in ("first", "latest"):
        raise ValueError("未知合入范围")
    selected = {}
    for number, matches in history.items():
        changes = [match for match in matches if match["matchedChange"]]
        selected[number] = (changes or matches)[0 if mode == "first" else -1]
    return selected
