#!/usr/bin/env python3
"""Generate a Coding Agent task from a Projex work item and its test branches."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import html
import json
import os
import re
import sys

from .cli_io import record_list, redact
from .gitlab_context import verify_branch
from .identifiers import RESOURCE_ID
from .projex_cli import PAGE_SIZE, SEARCH_LIMIT, get_sprint, projex_json, resolve_reference
from .settings import settings
from .sprint_branches import select_branches
from .workitem_context import WorkitemGraph, excerpt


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


def render_task(item, workitem_url, sprint, targets):
    subject = excerpt(item.get("subject"), 240)
    label = excerpt(item.get("serialNumber") or str(item["id"]), 100)
    sprint_name = excerpt(sprint.get("name"), 100)
    lines = [
        "# Coding Agent 开工任务", "",
        f"- 工作项 {label} {subject}".rstrip(),
        f"- 云效工作项链接 {workitem_url}",
        f"- 迭代 {sprint_name}（ID `{sprint['id']}`）", "",
        "## 应用与目标 test 分支", "",
    ]
    for target in targets:
        lines.extend([
            f"- {target.application}",
            f"  - GitLab 仓库 {target.repository_url}",
            f"  - 目标 test 分支 [`{target.branch}`]({target.branch_url})",
        ])

    description = str(item.get("description") or "").strip()
    if description and item.get("formatType") == "RICHTEXT":
        description = re.sub(r"(?i)<br\b[^>]*>|</(?:p|div|li|tr|h[1-6])>", "\n", description)
        description = html.unescape(re.sub(r"<[^>]*>", "", description)).strip()
    if description:
        lines.extend(["", "## 云效工作项说明", ""])
        lines.extend(f"> {line}" if line else ">" for line in description.splitlines())

    lines.extend([
        "", "## 交付要求", "",
        "根据云效工作项的范围和验收条件完成改动，并按仓库现有流程验证。",
        "把本次改动合入各应用指定的 test 分支，确认远端已包含改动后附上各仓库的合入提交链接。",
        "合入受阻时，标明待合入的仓库、目标分支及原因。",
    ])
    return "\n".join(lines)


def main(argv=None, *, prog=None):
    parser = argparse.ArgumentParser(prog=prog, description=__doc__)
    parser.add_argument("workitem", help="云效工作项分享链接")
    parser.add_argument("--app", action="append", required=True, help="迭代中登记的应用名，每个应用传一次")
    args = parser.parse_args(argv)

    try:
        reference, org_id, project_id, input_url = resolve_reference(
            args.workitem, None, None, os.environ.get("ALIBABA_CLOUD_YUNXIAO_API_BASE_URL"),
        )
        if not input_url or any(character.isspace() for character in input_url):
            raise ValueError("请提供完整的云效工作项分享链接。")
        if any(not name.strip() for name in args.app):
            raise ValueError("请提供迭代中登记的应用名。")
        item = WorkitemGraph(org_id).resolve_item(reference, project_id)
        sprint = resolve_sprint(item, project_id, org_id)
        try:
            targets = select_branches(sprint.get("description") or "", args.app)
        except ValueError as error:
            raise ValueError(f"迭代 {sprint.get('name') or sprint['id']}（{sprint['id']}）。{error}") from error
        for project, branch in dict.fromkeys((target.project, target.branch) for target in targets):
            verify_branch(project, branch)
        print(redact(render_task(item, input_url, sprint, targets)))
    except (RuntimeError, ValueError) as error:
        print(redact(str(error)), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
