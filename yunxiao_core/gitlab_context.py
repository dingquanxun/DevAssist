"""Read GitLab branches and MR metadata for Projex work items."""

from dataclasses import dataclass
import html
import os
import re
import shutil
import subprocess
from urllib.parse import quote, unquote, urlencode, urlsplit

from . import desktop_auth, gitlab_api
from .cli_io import cli_json, record_list
from .identifiers import SERIAL_NUMBER
from .settings import settings


URL_IN_TEXT = re.compile(r"https://[^\s<>\[\]()\"']+", re.IGNORECASE)
MR_PATH = re.compile(r"/([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+)/-/merge_requests/([1-9][0-9]*)(?:/.*)?\Z")
COMMIT_ID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")


@dataclass(frozen=True)
class BranchHead:
    commit: str
    source: str
    remote: str = ""


def mr_coordinates(url):
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme != "https" or parts.netloc.lower() != settings().gitlab_host:
        return None
    match = MR_PATH.fullmatch(unquote(parts.path))
    if not match:
        return None
    project, iid = match.groups()
    if any(part in (".", "..") for part in project.split("/")):
        return None
    return project, iid


def mr_url(project, iid):
    return f"https://{settings().gitlab_host}/{project}/-/merge_requests/{iid}"


def links_in_text(text):
    links = []
    for match in URL_IN_TEXT.findall(html.unescape(text or "")):
        coordinates = mr_coordinates(match.rstrip(".,;，。；"))
        if coordinates:
            links.append(mr_url(*coordinates))
    return links


def _desktop_token(host):
    if desktop_auth.configured("gitlab"):
        account = desktop_auth.read_service("gitlab")
        if account["host"] != host:
            raise RuntimeError("团队 GitLab 主机与已保存的账号不一致，请先核对配置。")
        return account["token"]
    if not shutil.which("glab"):
        raise RuntimeError("请在本机运行 configure_token.py --service gitlab，或使用已登录的 glab。")
    return None


def gitlab_get(endpoint, context, paginate=False):
    host = settings().gitlab_host
    token = _desktop_token(host)
    if token is not None:
        return gitlab_api.read(host, token, endpoint, paginate=paginate)
    command = ["glab", "api", "--hostname", host, "--method", "GET"]
    if paginate:
        command.append("--paginate")
    return cli_json([*command, endpoint], context)


def create_release_mr(project, source, target, sha):
    host = settings().gitlab_host
    token = _desktop_token(host)
    payload = {"source_branch": source, "target_branch": target,
               "title": f"Draft: 生产发布后将 {source} 合回 {target}",
               "description": f"已部署并验收的生产提交为 {sha}。请评审核对后合入。"}
    if token is not None:
        return gitlab_api.create_merge_request(host, token, project, payload)
    command = ["glab", "api", "--hostname", host, "--method", "POST",
               f"projects/{quote(project, safe='')}/merge_requests"]
    for key, value in payload.items():
        command.extend(["--raw-field", f"{key}={value}"])
    try:
        return cli_json(command, "生产分支合回主干")
    except RuntimeError:
        raise RuntimeError("glab 未确认创建 MR，请检查项目授权并重新查询已有 MR。") from None


def git_remotes(project):
    host = settings().gitlab_host
    return (f"git@{host}:{project}.git", f"https://{host}/{project}.git")


def gitlab_remote_project(remote):
    """Identify the project behind a GitLab checkout URL."""
    if not isinstance(remote, str):
        return None
    host = settings().gitlab_host
    prefix = f"git@{host}:"
    if remote.startswith(prefix):
        return remote[len(prefix):].removesuffix(".git")
    try:
        parts = urlsplit(remote)
    except ValueError:
        return None
    if parts.hostname == host and parts.scheme in {"https", "ssh"}:
        return parts.path.strip("/").removesuffix(".git")
    return None


def run_git(*args, timeout=15, isolated=False, ssh_command=None):
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_NO_REPLACE_OBJECTS": "1", "GIT_NO_LAZY_FETCH": "1"}
    if isolated:
        # A caller running inside a Git hook must not redirect the scratch repository.
        for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
                    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_SHALLOW_FILE", "GIT_NAMESPACE", "GIT_PREFIX"):
            env.pop(key, None)
    # Let Git honor the checkout's core.sshCommand, the SSH agent and GIT_SSH.
    if ssh_command:
        env.setdefault("GIT_SSH_COMMAND", ssh_command)
    env.setdefault("SSH_ASKPASS_REQUIRE", "never")
    return subprocess.run(
        ["git", "-c", "credential.interactive=false", *args], stdin=subprocess.DEVNULL,
        capture_output=True, text=True, errors="replace", env=env, timeout=timeout,
    )


def verify_branch(project, branch):
    """Confirm an exact remote ref with the API or existing Git credentials."""
    target = f"{project}@{branch}"
    desktop = desktop_auth.configured("gitlab")
    if desktop or shutil.which("glab"):
        endpoint = f"projects/{quote(project, safe='')}/repository/branches/{quote(branch, safe='')}"
        try:
            result = gitlab_get(endpoint, f"GitLab 分支 {target}")
            if isinstance(result, dict) and result.get("name") == branch:
                return BranchHead(str((result.get("commit") or {}).get("id") or ""),
                                  "gitlab_api" if desktop else "glab")
        except RuntimeError:
            if desktop:
                raise

    ref = f"refs/heads/{branch}"
    for remote in git_remotes(project):
        try:
            result = run_git("ls-remote", "--exit-code", "--heads", "--", remote, ref)
        except FileNotFoundError:
            break
        except (OSError, subprocess.TimeoutExpired):
            continue
        if result.returncode == 2:
            raise RuntimeError(f"GitLab 仓库 {project} 的远端分支 {branch} 不存在，请更新迭代中的登记。")
        if result.returncode == 0:
            for line in result.stdout.splitlines():
                commit, _, reference = line.partition("\t")
                if reference == ref and COMMIT_ID.fullmatch(commit):
                    return BranchHead(commit, "git", remote)
    raise RuntimeError(f"无法核对 GitLab 分支 {target}，请检查网络及本机 Git 或 glab 对该仓库的读取权限。")


def search_merge_requests(serial):
    query = urlencode({"scope": "all", "state": "all", "in": "title,description", "search": serial, "per_page": 100})
    context = f"GitLab MR search for {serial}"
    results = record_list(gitlab_get(f"merge_requests?{query}", context, paginate=True), context)
    word = re.compile(rf"(?<![A-Za-z0-9]){re.escape(serial)}(?![A-Za-z0-9])", re.IGNORECASE)
    for result in results:
        coordinates = mr_coordinates(result.get("web_url") or "")
        if coordinates and any(word.search(result.get(field) or "") for field in ("title", "description")):
            yield mr_url(*coordinates), result


def add_mr_details(merge_request, payload):
    for key in ("iid", "title", "state", "draft", "source_branch", "target_branch", "detailed_merge_status"):
        if payload.get(key) is not None:
            merge_request[key] = payload[key]
    pipeline = payload.get("head_pipeline") or payload.get("pipeline") or {}
    if pipeline.get("status"):
        merge_request["pipeline_status"] = pipeline["status"]


def collect_merge_requests(items, links_by_id, enabled):
    requests = {}
    for item_id, links in links_by_id.items():
        for url, evidence in links.items():
            mr = requests.setdefault(url, {"url": url, "workitem_matches": {}})
            mr["workitem_matches"][item_id] = evidence
    if not enabled:
        return {"status": "links_only", "merge_requests": list(requests.values()), "warnings": []}
    if not desktop_auth.configured("gitlab") and not shutil.which("glab"):
        return {
            "status": "unavailable", "merge_requests": list(requests.values()),
            "warnings": ["尚未配置 GitLab 桌面账号，也未找到 glab。请运行 configure_token.py --service gitlab。"],
        }

    warnings = []
    for url, mr in list(requests.items()):
        project, iid = mr_coordinates(url)
        try:
            result = gitlab_get(f"projects/{quote(project, safe='')}/merge_requests/{iid}", f"GitLab MR {project}!{iid}")
            if not isinstance(result, dict) or str(result.get("iid")) != iid:
                raise RuntimeError(f"GitLab MR {project}!{iid}: expected matching MR details")
            add_mr_details(mr, result)
        except RuntimeError as error:
            warnings.append(str(error))

    for item in items:
        item_id = str(item["id"])
        if links_by_id.get(item_id):
            continue
        serial = str(item.get("serialNumber") or "")
        if not SERIAL_NUMBER.fullmatch(serial):
            warnings.append(f"GitLab MR search skipped for work item {item_id}: no searchable work item number")
            continue
        try:
            for url, result in search_merge_requests(serial):
                mr = requests.setdefault(url, {"url": url, "workitem_matches": {}})
                mr["workitem_matches"][item_id] = "workitem_number"
                add_mr_details(mr, result)
        except RuntimeError as error:
            warnings.append(str(error))

    return {
        "status": "partial" if warnings else "queried",
        "merge_requests": list(requests.values()),
        "warnings": list(dict.fromkeys(warnings)),
    }
