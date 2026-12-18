#!/usr/bin/env python3
"""Generate a Coding Agent task from a Projex work item and its test branches."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
import sys

from .assignment import ALLOWED_PERMISSIONS, reference_only, render_task
from .cli_io import record_list, redact
from .gitlab_context import verify_branch
from .identifiers import RESOURCE_ID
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


def main(argv=None, *, prog=None):
    parser = argparse.ArgumentParser(prog=prog, description=__doc__, allow_abbrev=False)
    parser.add_argument("workitem", help="云效工作项编号、ID 或分享链接")
    parser.add_argument("--app", action="append", default=[], help="迭代登记的应用名，可重复")
    parser.add_argument("--project", help="按编号查找时的来源项目 ID")
    parser.add_argument("--organization-id")
    parser.add_argument("--allow", action="append", choices=ALLOWED_PERMISSIONS, default=[],
                        help="允许的操作，可重复。省略时只生成参考上下文")
    args = parser.parse_args(argv)

    try:
        reference, org_id, project_id, input_url = resolve_reference(
            args.workitem, args.organization_id, args.project, os.environ.get("ALIBABA_CLOUD_YUNXIAO_API_BASE_URL"),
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
        if not reference_mode:
            for project, branch in dict.fromkeys((target.project, target.branch) for target in targets):
                verify_branch(project, branch)
        print(redact(render_task(
            item, input_url or workitem_record(item)["url"], sprint, targets, parent=parent,
            parent_url=workitem_record(parent)["url"] if parent else None,
            permissions=args.allow, warnings=graph.warnings,
        )))
    except (RuntimeError, ValueError) as error:
        print(redact(str(error)), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
