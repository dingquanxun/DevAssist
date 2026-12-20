#!/usr/bin/env python3
"""Query Projex sprints, GitLab test branches, and optional Jenkins builds."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sys
from urllib.parse import quote

from .build_comments import collect, index_items
from .cli_io import redact, safe_json
from .gitlab_context import verify_branch
from .gitlab_evidence import HISTORY_LIMIT, branch_history, workitem_merges
from .identifiers import RESOURCE_ID
from .jenkins_build import JenkinsClient
from .list_sprint_items import sprint_items
from .projex_cli import get_sprint, projex_web_root, related_records, sprint_pages, sprint_url
from .settings import settings
from .sprint_branches import select_branches


def sprint_record(sprint, project_id):
    return {
        **{key: sprint.get(key) for key in ("id", "name", "status", "startDate", "endDate")},
        "projectId": project_id,
        "url": sprint_url(project_id, str(sprint["id"])),
    }


def list_sprints(project_id, organization_id, status):
    def matching_sprints(remote_status):
        return [
            sprint_record(sprint, project_id)
            for page in sprint_pages(project_id, organization_id, status=remote_status)
            for sprint in page if status is None or sprint.get("status") == status
        ]

    sprints = matching_sprints(status)
    fallback = bool(status and not sprints)
    if fallback:
        sprints = matching_sprints(None)
    return {"projectId": project_id, "status": status, "statusFallback": fallback, "sprints": sprints}


def workitem_record(item):
    project_id = str((item.get("space") or {}).get("id") or "")
    item_id = str(item["id"])
    section = {"Req": "req", "Task": "task", "Bug": "bug"}.get(item.get("categoryId"), "task")
    url = None
    if project_id:
        url = (f"{projex_web_root()}/projex/project/{quote(project_id, safe='')}/{section}"
               f"#openWorkitemIdentifier={quote(item_id, safe='')}")
    return {"id": item_id, "number": item.get("serialNumber"), "title": item.get("subject"),
            "projectId": project_id, "url": url}


def branch_report(target, items, checkouts, mode="first"):
    report = {"application": target.application, "repository": target.repository_url,
              "branch": target.branch, "branchUrl": target.branch_url, "remoteHead": None,
              "evidence": [], "warnings": []}
    try:
        head = verify_branch(target.project, target.branch)
        report.update(remoteHead=head.commit or None, remoteSource=head.source)
        if items:
            tip, commits, source = branch_history(target.project, target.branch, head, checkouts)
            report.update(remoteHead=tip, historySource=source, commitsScanned=len(commits), historyLimit=HISTORY_LIMIT)
            report["mergeMode"] = mode
            report["historyLimitReached"] = len(commits) >= HISTORY_LIMIT
            if report["historyLimitReached"]:
                report["warnings"].append(f"仅检查最近 {HISTORY_LIMIT} 条提交，首次和最近均限本次扫描范围。")
            for number, found in workitem_merges(tip, commits, items, mode).items():
                for evidence in found if mode == "all" else [found]:
                    report["evidence"].append({
                        "workItem": items[number], **evidence,
                        "integrationUrl": f"{target.repository_url}/-/commit/{evidence['integrationCommit']}",
                        "matchedCommitUrl": f"{target.repository_url}/-/commit/{evidence['matchedCommit']}",
                    })
    except RuntimeError as error:
        report["warnings"].append(str(error))
    return report


def read_comments(item_id, organization_id):
    warnings = []
    records = related_records(organization_id, "list-workitem-comments", item_id, warnings)
    if warnings:
        raise RuntimeError(" / ".join(warnings))
    return records


def jenkins_jobs(overrides):
    try:
        configured = json.loads(os.environ.get("JENKINS_JOBS") or "{}")
    except ValueError as error:
        raise ValueError("JENKINS_JOBS 应为应用名到 Jenkins Job 链接的 JSON 对象。") from error
    if not isinstance(configured, dict) or any(
        not app.strip() or not isinstance(job, str) or not job.strip() for app, job in configured.items()
    ):
        raise ValueError("JENKINS_JOBS 应为应用名到 Jenkins Job 链接的 JSON 对象。")
    return {app.strip().casefold(): job for app, job in
            [*settings().jenkins_jobs.items(), *configured.items(), *overrides]}


def jenkins_builds(targets, overrides, warnings):
    try:
        jobs = jenkins_jobs(overrides)
        selected = [(target, jobs[target.application.casefold()]) for target in targets
                    if target.application.casefold() in jobs]
        if not selected:
            if overrides:
                warnings.append("--jenkins-job 中的应用名没有匹配本次查询的迭代分支。")
            return []
        client = JenkinsClient.from_environment()
    except (ValueError, RuntimeError) as error:
        warnings.append(str(error))
        return []

    builds = []
    for target, job in selected:
        try:
            record = client.branch_build(job, target.project, target.branch)
            builds.append({"application": target.application, "branch": target.branch, **record})
        except (RuntimeError, ValueError) as error:
            warnings.append(f"应用 {target.application} 的 Jenkins 查询失败。{error}")
    return builds


def sprint_detail(args):
    sprint = get_sprint(args.sprint_id, args.project_id, args.organization_id)
    targets = select_branches(sprint.get("description") or "", args.app)
    sources = list(dict.fromkeys([("Project", args.project_id),
                                 *(("Project", project) for project in args.source_project),
                                 *(("Program", program) for program in args.program)]))
    rows = sprint_items(sources, args.sprint_id, "Req,Task,Bug", args.organization_id)
    scoped, items, warnings = index_items(map(workitem_record, rows), args.workitem or None)

    with ThreadPoolExecutor(max_workers=3) as pool:
        branches = list(pool.map(lambda target: branch_report(target, items, args.checkout, getattr(args, "merges", "first")), targets))
    builds, errors, coverage = collect(scoped, targets, lambda key: read_comments(key, args.organization_id))
    warnings.extend(errors)
    jenkins = jenkins_builds(targets, args.jenkins_job, warnings)
    return {
        "sprint": sprint_record(sprint, args.project_id),
        "sources": [{"spaceType": space_type, "id": space_id} for space_type, space_id in sources],
        "workItems": scoped, "commentCoverage": coverage, "branches": branches, "testEnvironmentBuilds": builds,
        "jenkinsBuilds": jenkins, "warnings": warnings,
    }


def main(argv=None, *, prog=None):
    parser = argparse.ArgumentParser(prog=prog, description=__doc__)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--project-id", required=True, help="云效迭代所属的项目 ID")
    common.add_argument("--organization-id", help="中心站组织 ID")
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("list", parents=[common], help="查询迭代，状态筛选为空时按记录复核")
    listing.add_argument("--status", choices=("TODO", "DOING", "ARCHIVED", "ALL"), default="DOING")
    detail = commands.add_parser("detail", parents=[common], help="查询迭代的 test 分支、合入和实际测试构建")
    detail.add_argument("--sprint-id", required=True)
    detail.add_argument("--app", action="append", help="限制到指定应用，可重复")
    detail.add_argument("--workitem", action="append", help="限制到指定工作项编号，可重复")
    detail.add_argument("--source-project", action="append", default=[], help="其他工作项来源项目 ID，可重复")
    detail.add_argument("--program", action="append", default=[], help="工作项来源项目集 ID，可重复")
    detail.add_argument("--merges", choices=("first", "latest", "all"), default="first",
                        help="每个工作项在该仓库内首次、最近或全部合入证据")
    detail.add_argument("--checkout", type=Path, action="append", default=[], help="用于读取提交历史的本地 Git checkout，可重复")
    detail.add_argument("--jenkins-job", nargs=2, action="append", default=[], metavar=("应用", "Job链接"),
                        help="为指定应用查询 Jenkins 构建，可重复，覆盖 JENKINS_JOBS 中的对应配置")
    args = parser.parse_args(argv)

    try:
        if not RESOURCE_ID.fullmatch(args.project_id):
            raise ValueError("请提供实际的云效项目 ID。")
        if args.command == "list":
            report = list_sprints(args.project_id, args.organization_id, None if args.status == "ALL" else args.status)
        else:
            if not RESOURCE_ID.fullmatch(args.sprint_id):
                raise ValueError("请提供实际的云效迭代 ID。")
            report = sprint_detail(args)
    except (RuntimeError, ValueError) as error:
        print(redact(str(error)), file=sys.stderr)
        return 1
    print(safe_json(report, redact))
    return 0


if __name__ == "__main__":
    sys.exit(main())
