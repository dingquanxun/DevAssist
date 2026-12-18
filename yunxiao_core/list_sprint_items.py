#!/usr/bin/env python3
"""List Projex work items assigned to a sprint across selected source spaces."""

import argparse
import sys

from .cli_io import redact, safe_json
from .projex_cli import summarize_item, workitem_pages


def sprint_items(sources, sprint_id, category, organization_id):
    by_id = {}
    for space_type, space_id in sources:
        for items in workitem_pages(space_type, space_id, category, organization_id):
            for item in items:
                sprint = item.get("sprint") or {}
                if str(sprint.get("id", "")) == sprint_id:
                    by_id.setdefault(str(item["id"]), summarize_item(item))
    return list(by_id.values())


def main(argv=None, *, prog=None):
    parser = argparse.ArgumentParser(prog=prog, description=__doc__)
    parser.add_argument("--sprint-id", required=True, help="Exact sprint ID")
    parser.add_argument("--project", action="append", default=[], help="Source project ID, repeatable")
    parser.add_argument("--program", action="append", default=[], help="Source program ID, repeatable")
    parser.add_argument("--category", default="Req,Task,Bug", help="Comma-separated work item categories")
    parser.add_argument("--effort", action="store_true", help="按唯一 ID 对账自身工时与登记人明细")
    parser.add_argument("--organization-id", help="Per-call central edition organization ID")
    args = parser.parse_args(argv)
    sources = list(dict.fromkeys(
        [("Project", project) for project in args.project] + [("Program", program) for program in args.program]
    ))
    if not sources:
        parser.error("provide at least one --project or --program source ID")

    try:
        items = sprint_items(sources, args.sprint_id, args.category, args.organization_id)
    except RuntimeError as error:
        print(error, file=sys.stderr)
        return 1
    report = {
        "sprintId": args.sprint_id,
        "sources": [{"spaceType": space_type, "id": space_id} for space_type, space_id in sources],
        "items": items,
    }
    if args.effort:
        from .connection import client
        from .effort import audit
        try:
            api = client(args.organization_id)
            report["effort"] = audit(api, [str(row["id"]) for row in items])
        except (ValueError, RuntimeError) as error:
            print(redact(str(error)), file=sys.stderr)
            return 1
    print(safe_json(report, redact))
    return 0


if __name__ == "__main__":
    sys.exit(main())
