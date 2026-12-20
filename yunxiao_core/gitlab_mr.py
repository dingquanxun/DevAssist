"""Read merge request metadata and diffs through the configured GitLab account."""
import argparse
import re
import sys
from urllib.parse import quote, unquote, urlencode, urlsplit

from .cli_io import record_list, redact, safe_json
from .gitlab_context import add_mr_details, gitlab_get, mr_coordinates, mr_url
from .settings import settings


def summary(project, row):
    if not isinstance(row, dict) or type(row.get("iid")) is not int or row["iid"] <= 0:
        raise RuntimeError("GitLab 未返回有效的合并请求编号。")
    result = {"url": mr_url(project, row["iid"])}
    add_mr_details(result, row)
    return result


def lookup(args):
    if args.url is not None:
        coords = mr_coordinates(args.url)
        if not coords:
            raise ValueError("请输入已配置 GitLab 主机上的 HTTPS 合并请求链接。")
        project, iid = coords
        endpoint = f"projects/{quote(project, safe='')}/merge_requests/{iid}"
        result = summary(project, gitlab_get(endpoint, "GitLab MR"))
        if str(result["iid"]) != iid:
            raise RuntimeError("GitLab 返回的合并请求编号与链接不一致。")
        if args.diff:
            result["diffs"] = record_list(gitlab_get(endpoint + "/diffs", "GitLab MR diff",
                                                     paginate=True), "GitLab MR diff")
        return result
    repo = urlsplit(args.repo)
    project = unquote(repo.path).strip("/").removesuffix(".git")
    if (repo.scheme != "https" or repo.netloc.lower() != settings().gitlab_host
            or repo.query or repo.fragment or "/" not in project
            or any(not re.fullmatch(r"[A-Za-z0-9_.-]+", part) or part in (".", "..", "-")
                   for part in project.split("/"))):
        raise ValueError("请输入已配置 GitLab 主机上的 HTTPS 仓库链接。")
    params = {"state": "opened", "scope": "all", "per_page": 100}
    if args.source_branch:
        params["source_branch"] = args.source_branch
    if args.reviewer_me:
        me = gitlab_get("user", "GitLab 当前用户")
        if not isinstance(me, dict) or type(me.get("id")) is not int:
            raise RuntimeError("无法确定 GitLab 当前用户。")
        params["reviewer_id"] = me["id"]
    endpoint = f"projects/{quote(project, safe='')}/merge_requests?{urlencode(params)}"
    rows = record_list(gitlab_get(endpoint, "GitLab MR", paginate=True), "GitLab MR")
    return [summary(project, row) for row in rows]


def main(argv=None, *, prog=None):
    parser = argparse.ArgumentParser(prog=prog, description="只读查询 GitLab 合并请求")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--url", help="合并请求 HTTPS 链接")
    target.add_argument("--repo", help="列出指定仓库尚未合入的 MR，使用 HTTPS 仓库链接")
    parser.add_argument("--diff", action="store_true", help="同时返回 GitLab 提供的代码差异")
    parser.add_argument("--source-branch", help="按源分支筛选列表")
    parser.add_argument("--reviewer-me", action="store_true", help="仅查询由我评审的合并请求")
    args = parser.parse_args(argv)
    if (args.url and (args.source_branch or args.reviewer_me)) or (args.repo and args.diff):
        parser.error("列表筛选请用 --repo，查看差异请用 --url。")
    try:
        print(safe_json(lookup(args), redact))
    except (RuntimeError, ValueError) as error:
        print(redact(str(error)), file=sys.stderr)
        return 1
    return 0
