#!/usr/bin/env python3
"""Read the Projex requirements, subtasks, effort, comments, and GitLab MRs for one work item."""

import argparse
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal, InvalidOperation
import html
import json
import os
import re
import sys

from .cli_io import redact
from .gitlab_context import collect_merge_requests, links_in_text
from .identifiers import SERIAL_NUMBER
from .projex_cli import get_workitem, related_records, resolve_reference, summarize_item, workitem_pages
from .settings import settings


PLAN_FIELDS = ("计划开始时间", "计划提测时间", "计划完成时间")
EFFORT = (
    ("estimated", "预计工时", "list-estimated-efforts", "spentTime"),
    ("actual", "实际工时", "list-effort-records", "actualTime"),
)


class WorkitemGraph:
    def __init__(self, organization_id):
        self.organization_id = organization_id
        self.cache = {}
        self.unavailable = set()
        self.edges = {}
        self.warnings = []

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

    def get_related_item(self, item_id):
        if item_id in self.unavailable:
            return None
        try:
            return self.get_item(item_id)
        except RuntimeError as error:
            self.unavailable.add(item_id)
            self.warnings.append(str(error))
            return None

    def relation_ids(self, item_id, relation_type):
        records = related_records(self.organization_id, "list-workitem-relation-records", item_id, self.warnings,
                                  "--relation-type", relation_type)
        return dict.fromkeys(
            str(row["resourceId"]) for row in records
            if row.get("resourceId") and row.get("resourceType", "WORKITEM") == "WORKITEM"
        )

    def connect(self, left, right, relation_type):
        self.edges[left, right, relation_type] = {"from": left, "to": right, "type": relation_type}

    def read(self, selected):
        ancestors = {str(selected["id"]): selected}
        anchor = selected
        while anchor.get("categoryId") != "Req" and anchor.get("parentId"):
            parent_id = str(anchor["parentId"])
            if parent_id in ancestors:
                self.warnings.append(f"parent cycle at work item {parent_id}")
                break
            parent = self.get_related_item(parent_id)
            if parent is None:
                break
            self.connect(str(parent["id"]), str(anchor["id"]), "SUB")
            anchor = parent
            ancestors[str(anchor["id"])] = anchor

        anchor_id = str(anchor["id"])
        roots = {anchor_id: anchor}
        for peer_id in self.relation_ids(anchor_id, "ASSOCIATED"):
            if peer_id in ancestors:
                continue
            peer = self.get_related_item(peer_id)
            if peer and peer.get("categoryId") == "Req":
                roots[peer_id] = peer
                self.connect(anchor_id, str(peer["id"]), "ASSOCIATED")

        pending = deque(roots.values())
        pending.extend(reversed(list(ancestors.values())[:-1]))
        items = {}
        while pending:
            item = pending.popleft()
            item_id = str(item["id"])
            if item_id in items:
                continue
            items[item_id] = item
            for child_id in self.relation_ids(item_id, "SUB"):
                child = self.get_related_item(child_id)
                if child is not None:
                    self.connect(item_id, str(child["id"]), "SUB")
                    pending.append(child)
        return anchor_id, list(items.values())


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
            args.workitem, args.organization_id, args.project, os.environ.get("ALIBABA_CLOUD_YUNXIAO_API_BASE_URL"),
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
            "gitlab": collect_merge_requests(rows, links_by_id, enabled=not args.no_gitlab),
            "warnings": list(dict.fromkeys(warnings)),
        }
    except (RuntimeError, ValueError) as error:
        print(redact(str(error)), file=sys.stderr)
        return 1
    print(redact(json.dumps(report, ensure_ascii=False, indent=2)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
