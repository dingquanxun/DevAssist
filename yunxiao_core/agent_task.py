#!/usr/bin/env python3
"""Generate a Coding Agent task from a Projex work item and its test branches."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys

from .assignment import ALLOWED_PERMISSIONS, reference_only, render_task
from . import desktop_auth, task_usage, usage_worker
from .cli_io import record_list, redact
from .gitlab_context import verify_branch
from .gitlab_evidence import checkout_project
from .identifiers import RESOURCE_ID
from .merge_check import check_merge
from .projex_cli import PAGE_SIZE, SEARCH_LIMIT, get_sprint, projex_json, resolve_reference
from .settings import settings
from .sprint_branches import select_branches
from .sprint_query import workitem_record
from .workitem_context import WorkitemGraph


def project_groups(organization_id):
    # The work item response contains the sprint ID, while GetSprint also needs its owning project.
    development = settings().development_project
    if development:
        condition = {
            "fieldIdentifier": "name", "className": "string", "format": "input",
            "operator": "BETWEEN", "value": [development], "toValue": None,
        }
        preferred = projex_json(
            "search-projects", "--conditions", json.dumps({"conditionGroups": [[condition]]}, ensure_ascii=False),
            "--page", "1", "--per-page", "20", organization_id=organization_id,
        )
        yield [str(row["id"]) for row in record_list(preferred, "查找研发项目")
               if row.get("id") and row.get("name") == development]

    seen = set()
    for page in range(1, SEARCH_LIMIT // PAGE_SIZE + 1):
        projects = record_list(projex_json(
            "search-projects", "--page", str(page), "--per-page", str(PAGE_SIZE),
            organization_id=organization_id,
        ), "查找可访问项目")
        ids = [str(row["id"]) for row in projects if row.get("id")]
        if ids and set(ids) <= seen:
            raise RuntimeError(f"项目搜索在第 {page} 页返回重复结果。")
        seen.update(ids)
        yield ids
        if len(projects) < PAGE_SIZE:
            return
    raise RuntimeError(f"查找迭代归属时达到 {SEARCH_LIMIT} 个项目的搜索上限。")


def resolve_sprint(item, linked_project, organization_id):
    sprint_id = str((item.get("sprint") or {}).get("id") or "")
    if not RESOURCE_ID.fullmatch(sprint_id):
        raise ValueError("该工作项缺少有效的迭代 ID，请先把它安排到目标迭代。")

    checked = set()
    errors = []

    def lookup(project_id):
        try:
            return get_sprint(sprint_id, project_id, organization_id), None
        except RuntimeError as error:
            return None, error

    source_project = str((item.get("space") or {}).get("id") or "")
    for project_id in dict.fromkeys([source_project, linked_project]):
        if project_id and RESOURCE_ID.fullmatch(project_id):
            checked.add(project_id)
            sprint, error = lookup(project_id)
            if sprint is not None:
                return sprint
            errors.append(error)

    workers = 6
    try:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for group in project_groups(organization_id):
                candidates = [project_id for project_id in dict.fromkeys(group)
                              if project_id not in checked and RESOURCE_ID.fullmatch(project_id)]
                checked.update(candidates)
                for start in range(0, len(candidates), workers):
                    for sprint, _ in pool.map(lookup, candidates[start:start + workers]):
                        if sprint is not None:
                            return sprint
    except RuntimeError as error:
        errors.append(error)
    detail = f" {errors[0]}" if errors else ""
    raise RuntimeError(f"无法读取该工作项所属的迭代 {sprint_id}。请核对迭代归属和云效权限。{detail}")


def _per_app(rows, targets, option):
    names = {target.application.casefold() for target in targets}
    result = {}
    for app, *values in rows:
        key = app.strip().casefold()
        if key not in names or key in result or not all(value.strip() for value in values):
            raise ValueError(f"{option} 需对应已选应用，每个应用只能指定一次，参数不能为空。")
        result[key] = values
    return result


def _preflight(targets, args):
    locations = _per_app(args.merge_check, targets, "--merge-check")
    baselines = _per_app(args.baseline, targets, "--baseline")
    reports = {}
    for target in targets:
        key = target.application.casefold()
        if key in locations:
            checkout, feature = locations[key]
        else:
            checkout, feature = Path.cwd(), None
            try:
                project = checkout_project(checkout)
            except (OSError, ValueError, subprocess.TimeoutExpired):
                project = None
            if project != target.project:
                try:
                    verify_branch(target.project, target.branch)
                    reports[target.application] = {
                        "ok": False, "status": "pending",
                        "message": "已核对目标分支，待指定本应用的 checkout 和功能分支后再预检。",
                    }
                except RuntimeError as error:
                    reports[target.application] = {"ok": False, "status": "unknown", "message": str(error)}
                continue
        reports[target.application] = check_merge(
            checkout, target.branch, feature, project=target.project, main=args.main or "main",
            baseline=baselines[key][0] if key in baselines else None, full=args.full,
        )
    return reports


def main(argv=None, *, prog=None):
    parser = argparse.ArgumentParser(prog=prog, description=__doc__, allow_abbrev=False)
    parser.add_argument("workitem", help="云效工作项编号、ID 或分享链接")
    parser.add_argument("--app", action="append", default=[], help="迭代登记的应用名，可重复")
    parser.add_argument("--project", help="按编号查找时的来源项目 ID")
    parser.add_argument("--organization-id")
    parser.add_argument("--allow", action="append", choices=ALLOWED_PERMISSIONS, default=[],
                        help="允许的操作，可重复。省略时只生成参考上下文")
    parser.add_argument("--no-track", action="store_true", help="本次开工不自动关联 Codex 用量")
    parser.add_argument("--merge-check", action="append", nargs=3, default=[], metavar=("APP", "CHECKOUT", "FEATURE"),
                        help="合入预检使用的应用、仓库路径、功能分支。默认按当前仓库和分支匹配，可重复")
    parser.add_argument("--baseline", action="append", nargs=2, default=[], metavar=("APP", "SHA"),
                        help="该应用明确约定的迭代基线完整 SHA，可重复")
    parser.add_argument("--main", help="合入预检的主干分支名，默认 main")
    parser.add_argument("--full", action="store_true", help="按完整提交和文件列表预检，任务说明仍展示摘要")
    args = parser.parse_args(argv)

    try:
        region = desktop_auth.setting(desktop_auth.REGION)
        reference, org_id, project_id, input_url = resolve_reference(
            args.workitem, args.organization_id, args.project, region,
        )
        if any(not name.strip() for name in args.app):
            raise ValueError("请提供迭代中登记的应用名。")
        graph = WorkitemGraph(org_id)
        item = graph.resolve_item(reference, project_id)
        parent_id = item.get("parentId")
        if not parent_id:
            parents = graph.relation_ids(str(item["id"]), "PARENT")
            if len(parents) == 1:
                parent_id = parents[0]
            elif parents:
                graph.warnings.append("无法确定唯一直接父项。")
        parent = graph.get_related_item(str(parent_id)) if parent_id else None
        sprint, targets = None, []
        if (item.get("sprint") or {}).get("id"):
            try:
                sprint = resolve_sprint(item, project_id, org_id)
            except (RuntimeError, ValueError) as error:
                graph.warnings.append(str(error))
        reference_mode = reference_only(item, sprint, args.allow)
        if not reference_mode and not args.app:
            raise ValueError("生成交付要求时需用 --app 指定本次应用。")
        if args.app and sprint:
            try:
                targets = select_branches(sprint.get("description") or "", args.app)
            except ValueError as error:
                if not reference_mode:
                    raise
                graph.warnings.append(str(error))
        checks = {}
        if not reference_mode and "merge" in args.allow:
            checks = _preflight(targets, args)
        elif not reference_mode:
            if args.merge_check or args.baseline or args.main or args.full:
                raise ValueError("只读预检请使用 merge-check，派工预检仅适用于已授权合入的任务。")
            for project, branch in dict.fromkeys((target.project, target.branch) for target in targets):
                verify_branch(project, branch)
        print(redact(render_task(
            item, input_url or workitem_record(item)["url"], sprint, targets, parent=parent,
            parent_url=workitem_record(parent)["url"] if parent else None,
            permissions=args.allow, warnings=graph.warnings, merge_checks=checks,
        )))
        blocked = any(not report["ok"] for report in checks.values())
        executable = not blocked or any(p in args.allow for p in ("develop", "test"))
        if (not reference_mode and executable and not args.no_track and task_usage.current_session()):
            try:
                usage = task_usage.start(item, org_id, region)
                usage_worker.schedule(usage)
                record = usage["workitem"]
                print(f"已关联本机 Codex 用量　{record['number']}「{record['title']}」")
                print("Codex 子会话自动继承。已获授权调用 pi、Kimi 或 Antigravity 时，"
                      "用 task-usage run pi、kimi 或 agy 执行并记录本次用量。")
                if usage.get("warning"):
                    print(usage["warning"], file=sys.stderr)
            except task_usage.ERRORS:
                print("未能关联本机 Codex 用量，请核对会话和工作项，使用 task-usage status 查看。", file=sys.stderr)
        if blocked:
            return 1
    except (RuntimeError, ValueError) as error:
        print(redact(str(error)), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
