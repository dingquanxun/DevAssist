#!/usr/bin/env python3
"""Read the Projex requirements, subtasks, effort, comments, and GitLab MRs for one work item."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal, InvalidOperation
import html
import re
import sys

from . import desktop_auth
from .cli_io import redact, safe_json
from .gitlab_context import collect_merge_requests, links_in_text
from .graph import Graph
from .identifiers import SERIAL_NUMBER
from .projex_cli import get_workitem, related_records, resolve_reference, summarize_item, workitem_pages
from .settings import settings


PLAN_FIELDS = ("计划开始时间", "计划提测时间", "计划完成时间")
EFFORT = (
    ("estimated", "预计工时", "list-estimated-efforts", "spentTime"),
    ("actual", "实际工时", "list-effort-records", "actualTime"),
)


class WorkitemGraph(Graph):
    def get_item(self, reference):
        if reference not in self.cache:
            value = get_workitem(reference, self.organization_id)
            self.cache[reference] = self.cache[str(value["id"])] = value
        return self.cache[reference]

    def resolve_item(self, reference, project_id):
        try:
            return self.get_item(reference)
        except RuntimeError as error:
            if not project_id or not SERIAL_NUMBER.fullmatch(reference):
                raise
            for page in workitem_pages("Project", project_id, "Req,Task,Bug", self.organization_id):
                for item in page:
                    if (item.get("serialNumber") or "").casefold() == reference.casefold():
                        return self.get_item(str(item["id"]))
            raise error

    def records(self, owner_id, relation_type):
        warnings = []
        rows = related_records(self.organization_id, "list-workitem-relation-records", owner_id,
                               warnings, "--relation-type", relation_type)
        if warnings:
            raise RuntimeError(" / ".join(warnings))
        return rows


def display_field(item, name):
    for field in item.get("customFieldValues") or []:
        if field.get("fieldName") == name:
            for value in field.get("values") or []:
                for key in ("displayValue", "identifier"):
                    if value.get(key) not in (None, ""):
                        yield str(value[key])


def hours(value):
    try:
        number = Decimal(re.sub(r"\s*(?:小时|h)\s*$", "", str(value).strip(), flags=re.IGNORECASE))
    except InvalidOperation:
        return None
    return number if number.is_finite() and number >= 0 else None


def effort_summary(item, organization_id, warnings):
    summary = {}
    for kind, heading, operation, record_key in EFFORT:
        direct = next((value for value in map(hours, display_field(item, heading)) if value is not None), None)
        total = next((value for value in map(hours, display_field(item, heading + "汇总")) if value is not None), None)
        source = "field" if direct is not None else None
        if direct is None:
            item_id = str(item["id"])
            records = related_records(organization_id, operation, item_id, warnings)
            values = [hours(record.get(record_key)) for record in records]
            if values and None in values:
                warnings.append(f"{operation} for {item_id}: missing or invalid hours in a returned record")
            elif values:
                direct, source = sum(values), "records"
        summary[kind] = {
            "hours": format(direct, "f") if direct is not None else None,
            "source": source,
            "rollup_hours": format(total, "f") if total is not None else None,
        }
    return summary


def excerpt(text, limit):
    cleaned = " ".join(re.sub(r"<[^>]*>", " ", html.unescape(text or "")).split())
    cleaned = redact(cleaned)
    return cleaned[:limit] + ("…" if len(cleaned) > limit else "")


def item_role(item):
    category = item.get("categoryId")
    if category != "Req":
        return "task" if category == "Task" else "workitem"
    type_name = (item.get("workitemType") or {}).get("name")
    if type_name in ("技术类需求", "技术需求"):
        return "technical_requirement"
    if type_name in ("业务类需求", "业务需求"):
        return "business_requirement"
    business = settings().business_project
    if business and (item.get("space") or {}).get("name") == business:
        return "business_requirement"
    return "requirement"


def enrich_item(item, organization_id):
    item_id = str(item["id"])
    warnings = []
    summary = summarize_item(item)
    summary.pop("customFieldValues", None)
    summary["role"] = item_role(item)
    if item.get("categoryId") == "Req":
        summary["description_excerpt"] = excerpt(item.get("description"), 600)
    planned = {field: next(display_field(item, field), None) for field in PLAN_FIELDS}
    summary["planned_dates"] = {field: value for field, value in planned.items() if value is not None}
    summary["effort"] = effort_summary(item, organization_id, warnings)

    comments = related_records(organization_id, "list-workitem-comments", item_id, warnings)
    links = dict.fromkeys(links_in_text(item.get("description")), "description")
    for comment in comments:
        links.update(dict.fromkeys(links_in_text(comment.get("content")), "comment"))
    latest = max(comments, key=lambda row: str(row.get("gmtCreate") or ""), default=None)
    summary["latest_comment"] = None if latest is None else {
        "id": latest.get("id"), "author": (latest.get("user") or {}).get("name"),
        "created_at": latest.get("gmtCreate"), "excerpt": excerpt(latest.get("content"), 300),
    }
    return summary, links, warnings


def main(argv=None, *, prog=None):
    parser = argparse.ArgumentParser(prog=prog, description=__doc__)
    parser.add_argument("workitem", help="Projex share link, work item number, or internal ID")
    parser.add_argument("--organization-id", help="Central edition organization ID")
    parser.add_argument("--project", help="Source project ID for scoped work item number lookup if needed")
    parser.add_argument("--no-gitlab", action="store_true", help="Keep MR links from Projex and skip remote GitLab calls")
    args = parser.parse_args(argv)

    try:
        reference, org_id, project_id, input_url = resolve_reference(
            args.workitem, args.organization_id, args.project, desktop_auth.setting(desktop_auth.REGION),
        )
        graph = WorkitemGraph(org_id)
        selected = graph.resolve_item(reference, project_id)
        anchor_id, items = graph.read(selected)
        with ThreadPoolExecutor(max_workers=6) as pool:
            details = list(pool.map(lambda item: enrich_item(item, org_id), items))
        rows = [row for row, _, _ in details]
        links_by_id = {str(row["id"]): links for row, links, _ in details if links}
        warnings = graph.warnings + [warning for _, _, errors in details for warning in errors]
        report = {
            "input_url": input_url, "selected_workitem_id": str(selected["id"]), "anchor_workitem_id": anchor_id,
            "workitems": rows, "relationships": list(graph.edges.values()),
            "relationshipsComplete": graph.complete, "ignoredRelations": graph.ignored,
            "relationshipScope": "到首个需求路径上的直接关联及各节点子树，跨迭代收尾需另用 closeout",
            "gitlab": collect_merge_requests(rows, links_by_id, enabled=not args.no_gitlab),
            "warnings": list(dict.fromkeys(warnings)),
        }
    except (RuntimeError, ValueError) as error:
        print(redact(str(error)), file=sys.stderr)
        return 1
    print(safe_json(report, redact))
    return 0


if __name__ == "__main__":
    sys.exit(main())
