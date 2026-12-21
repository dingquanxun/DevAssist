"""Open a review for the exact verified production branch. Never push or merge the trunk."""

import argparse
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from urllib.parse import quote, urlencode

from . import merge_check as mc, release
from .cli_io import record_list, redact, safe_json
from .git_delivery import PRODUCTION, check_origin
from .gitlab_context import create_release_mr, gitlab_get, mr_url


def _verified_build(repo, evidence, sha):
    builds = json.loads(Path(evidence).expanduser().read_text(encoding="utf-8"))
    environments = release.report(repo, sha, builds)["environments"]
    prod = [v for name, v in environments.items() if name.casefold() in ("production", "prod", "生产", "生产环境")]
    if len(prod) != 1:
        raise ValueError("需要一组明确的生产环境记录，不能用 UAT 记录代替。")
    latest = prod[0]["latestAttempt"]
    if (prod[0]["status"] != "released" or latest["deployment"] != "success" or not latest["verified"]
            or latest["result"].casefold() != "success" or latest["commit"].lower() != sha):
        raise ValueError("最新生产构建、部署、验收和当前生产分支完整 SHA 未全部匹配，暂停发起 MR。")
    return latest["number"]


def _same_project(row):
    source = row.get("source_project_id")
    return type(source) is int and source > 0 and source == row.get("target_project_id")


def _open_mr(endpoint, source, target):
    params = urlencode({"state": "opened", "scope": "all", "source_branch": source, "target_branch": target})
    rows = record_list(gitlab_get(f"{endpoint}?{params}", "查询生产分支 MR", paginate=True), "GitLab MR")
    matches = []
    for row in rows:
        if (row.get("source_branch") != source or row.get("target_branch") != target
                or row.get("state") != "opened" or type(row.get("source_project_id")) is not int
                or type(row.get("target_project_id")) is not int):
            raise RuntimeError("已有 MR 的项目或分支信息不完整，请先核对。")
        if _same_project(row):
            matches.append(row)
    if len(matches) > 1:
        raise RuntimeError("存在多条匹配的 MR，请先核对已有记录。")
    return matches[0] if matches else None


def _confirm(repo, project, heads):
    check_origin(repo, project)
    if mc._remote_heads(repo, list(heads)) != heads:
        raise RuntimeError("生产分支或主干已变化，请重新核对发布记录和已有 MR。")


def prepare(checkout, project, production, main, evidence, apply=None):
    repo = Path(checkout).expanduser().resolve()
    mc._validate(repo, [production, main])
    if not PRODUCTION.match(production) or main not in ("main", "master"):
        raise ValueError("发布后只允许从生产分支向 main 或 master 发起评审。")
    origin = check_origin(repo, project)
    heads = mc._remote_heads(repo, [production, main])
    source, target = heads[production], heads[main]
    if apply is not None and list(apply) != [source, target]:
        raise ValueError("生产分支或主干与预览的 SHA 不一致，请重新核对。")
    with TemporaryDirectory(prefix="devassist-release-") as temp:
        scratch = Path(temp)
        mc._prepare(repo, scratch, origin, heads)
        number = _verified_build(scratch, evidence, source)
        contains = mc._run(scratch, "merge-base", "--is-ancestor", source, target)
        if contains.returncode not in (0, 1):
            raise RuntimeError("无法核实生产提交是否已在主干。")
    report = {"ok": True, "project": project, "source": production, "target": main,
              "sourceSha": source, "targetSha": target, "productionBuild": number}
    if contains.returncode == 0:
        _confirm(repo, project, heads)
        return {**report, "status": "already_merged"}

    endpoint = f"projects/{quote(project, safe='')}/merge_requests"
    row = _open_mr(endpoint, production, main)
    _confirm(repo, project, heads)
    existing = row is not None
    if not existing:
        if apply is None:
            return {**report, "status": "ready", "message": "已核对发布记录，尚未创建 MR。"}
        row = create_release_mr(project, production, main, source)
    iid = row.get("iid") if isinstance(row, dict) else None
    if type(iid) is not int or iid <= 0:
        raise RuntimeError("GitLab 未返回有效 MR 编号，先查已有记录，勿重复发起。")
    url = mr_url(project, iid)
    detail = gitlab_get(f"{endpoint}/{iid}", "回读生产分支 MR")
    if (not isinstance(detail, dict) or detail.get("iid") != iid or not _same_project(detail)
            or detail.get("source_branch") != production or detail.get("target_branch") != main
            or detail.get("state") != "opened" or detail.get("sha") != source):
        raise RuntimeError(f"MR 与发布记录不一致或尚未就绪，请人工核对 {url}，不要重复发起。")
    _confirm(repo, project, heads)
    return {**report, "status": "existing" if existing else "created", "url": url,
            "draft": detail.get("draft"), "state": "opened"}


def main(argv=None, *, prog=None):
    parser = argparse.ArgumentParser(prog=prog, description="生产发布并验收后发起主干评审，默认只查", allow_abbrev=False)
    parser.add_argument("--checkout", default=".")
    parser.add_argument("--project", required=True, help="GitLab 路径，如 group/app")
    parser.add_argument("--production", required=True, help="本轮生产分支")
    parser.add_argument("--main", choices=("main", "master"), default="master")
    parser.add_argument("--evidence", required=True, help="与 release 相同的部署和验收记录 JSON")
    parser.add_argument("--apply", nargs=2, metavar=("PROD_SHA", "MAIN_SHA"), help="按预览的两个完整 SHA 创建草稿 MR")
    args = parser.parse_args(argv)
    try:
        result = prepare(**vars(args))
    except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as error:
        reason = str(error) if isinstance(error, (RuntimeError, ValueError)) else "请核对证据文件和远端仓库连接。"
        if args.apply:
            reason += " 未确认 MR 状态，先查询已有记录再决定是否重试。"
        result = {"ok": False, "status": "unknown", "message": reason}
    print(safe_json(result, redact))
    return 0 if result["ok"] else 1
