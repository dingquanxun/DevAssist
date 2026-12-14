#!/usr/bin/env python3
"""Create a Projex sprint with test branches or register apps on an existing sprint."""

import argparse
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import tempfile

from .cli_io import redact
from .gitlab_context import verify_branch
from .identifiers import RESOURCE_ID
from .projex_cli import get_sprint, projex_json, sprint_pages, sprint_url
from .sprint_branches import extend_branch_table, registration_target, select_branches


SHANGHAI = timezone(timedelta(hours=8))
DESCRIPTION_LIMIT = 100


def resource_id(value):
    if not RESOURCE_ID.fullmatch(value):
        raise argparse.ArgumentTypeError("请传入有效的云效资源 ID。")
    return value


def registration_targets(values):
    targets = {}
    for fields in values:
        if len(fields) not in (2, 3):
            raise ValueError("每个 --branch 接收应用名和分支链接，或应用名、仓库链接和分支名。")
        target = registration_target(*fields)
        key = target.application.casefold()
        existing = targets.get(key)
        if existing and (existing.project, existing.branch) != (target.project, target.branch):
            raise ValueError(f"本次为应用 {target.application} 提供了不同的 test 分支，请确认本轮用哪一条。")
        targets.setdefault(key, target)
    return list(targets.values())


@contextmanager
def project_write_lock(project_id, organization_id):
    # Serialize writes from this computer. The remote is reread before updating its description.
    endpoint = os.environ.get("ALIBABA_CLOUD_YUNXIAO_API_BASE_URL", "")
    organization = organization_id or os.environ.get("ALIBABA_CLOUD_YUNXIAO_ORGANIZATION_ID", "")
    key = json.dumps([str(Path.home()), endpoint, organization, project_id])
    lockfile = Path(tempfile.gettempdir()) / f"yunxiao-sprint-{sha256(key.encode()).hexdigest()}.lock"
    with lockfile.open("ab") as handle:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def sprint_named(name, project_id, organization_id):
    matches = {}
    for rows in sprint_pages(project_id, organization_id, name=name):
        matches.update((str(row["id"]), row) for row in rows if row.get("name") == name)
        if len(matches) > 1:
            ids = "、".join(matches)
            raise ValueError(f"项目中有多个名为 {name} 的迭代（{ids}），补登记时请指定迭代 ID。")
    return next(iter(matches.values()), None)


def sprint_date(value):
    if value is None or value == "":
        return None
    text = str(value)
    if text.lstrip("-").isdigit():
        instant = datetime.fromtimestamp(int(text) / 1000, SHANGHAI)
        if instant.time() == time.min:
            return instant.date().isoformat()
    return text


def owner_ids(sprint):
    owners = sprint.get("owners") or []
    return [str(owner.get("id") or "") if isinstance(owner, dict) else str(owner) for owner in owners]


def unchanged_sprint_fields(sprint):
    fields = {key: sprint.get(key) for key in ("name", "startDate", "endDate", "capacityHours")}
    for key in ("startDate", "endDate"):
        value = fields[key]
        if isinstance(value, str) and value.lstrip("-").isdigit():
            fields[key] = int(value)
    fields["owners"] = sorted(owner_ids(sprint))
    return fields


def registered_description(original, targets):
    description = extend_branch_table(original, targets)
    saved = select_branches(description, [target.application for target in targets])
    if [(row.project, row.branch) for row in saved] != [(row.project, row.branch) for row in targets]:
        raise ValueError("请核对分支登记。生成的描述无法按原仓库和分支读回。")
    return description


def check_description_length(description, web_url):
    if len(description) > DESCRIPTION_LIMIT:
        raise ValueError(
            f"拟保存的迭代描述有 {len(description)} 个字符，超过云效命令行接口的 {DESCRIPTION_LIMIT} 字符上限。"
            f"请打开云效网页保存 {web_url}\n\n可复制的完整迭代描述\n{description}"
        )


def matches_creation(sprint, args, targets):
    if not sprint:
        return False
    description = sprint.get("description") or ""
    return (
        sprint.get("name") == args.name
        and sprint_date(sprint.get("startDate")) == args.start_date.isoformat()
        and sprint_date(sprint.get("endDate")) == args.end_date.isoformat()
        and set(owner_ids(sprint)) == set(args.owner)
        and args.description in description
        and extend_branch_table(description, targets) == description
    )


def create_sprint(args, targets):
    project_id, organization_id = args.project_id, args.organization_id
    description = registered_description(args.description, targets)
    existing = sprint_named(args.name, project_id, organization_id)
    if existing:
        if matches_creation(existing, args, targets):
            return "已存在", existing
        raise ValueError(f"项目已有名为 {args.name} 的迭代（{existing['id']}）。请用补登记入口处理该迭代。")

    check_description_length(description, sprint_url(project_id))
    parameters = [f"--name={args.name}", f"--description={description}", "--owners", *dict.fromkeys(args.owner),
                  f"--start-date={args.start_date}", f"--end-date={args.end_date}"]
    try:
        result = projex_json("create-sprint", "--id", project_id, *parameters, organization_id=organization_id)
    except RuntimeError as error:
        # The service may have committed the create before the CLI received the response.
        try:
            existing = sprint_named(args.name, project_id, organization_id)
        except RuntimeError as read_error:
            raise RuntimeError(f"迭代 {args.name} 的创建结果待核实。请在云效查同名迭代。{error}") from read_error
        if matches_creation(existing, args, targets):
            return "已创建并核对", existing
        raise RuntimeError(f"未能确认迭代 {args.name} 已创建。{error}") from error

    sprint_id = str(result.get("id") or "") if isinstance(result, dict) else ""
    try:
        if RESOURCE_ID.fullmatch(sprint_id):
            sprint = get_sprint(sprint_id, project_id, organization_id)
        else:
            sprint = sprint_named(args.name, project_id, organization_id)
    except RuntimeError as error:
        raise RuntimeError(f"创建请求已返回，请在云效核对迭代 {args.name}（{sprint_id or 'ID 待确认'}）。{error}") from error
    if not matches_creation(sprint, args, targets):
        raise RuntimeError(f"创建请求已返回，请在云效核对迭代 {args.name}（{sprint_id or 'ID 待确认'}）的设置和分支表。")
    return "已创建", sprint


def register_branches(args, targets):
    sprint_id, project_id, organization_id = args.sprint_id, args.project_id, args.organization_id
    current = get_sprint(sprint_id, project_id, organization_id)
    for _ in range(3):
        original = current.get("description") or ""
        description = registered_description(original, targets)
        if description == original:
            return "已登记", current
        latest = get_sprint(sprint_id, project_id, organization_id)
        if latest == current:
            break
        current = latest
    else:
        raise RuntimeError(f"迭代 {sprint_id} 正在被更新，请稍后重新读取再补登记。")

    web_url = sprint_url(project_id, sprint_id)
    check_description_length(description, web_url)
    original_fields = unchanged_sprint_fields(current)
    write_error = None
    try:
        projex_json(
            "update-sprint", "--project-id", project_id, "--id", sprint_id,
            f"--name={current['name']}", f"--description={description}",
            organization_id=organization_id, allow_empty=True,
        )
    except RuntimeError as error:
        write_error = error
    try:
        saved = get_sprint(sprint_id, project_id, organization_id)
    except RuntimeError as error:
        raise RuntimeError(f"未能读回迭代 {sprint_id}，请核对云效中的分支表。{write_error or error}") from error
    saved_fields = unchanged_sprint_fields(saved)
    changes = [f"{key} {before} → {saved_fields[key]}" for key, before in original_fields.items()
               if saved_fields[key] != before]
    if changes:
        raise RuntimeError(f"迭代读回发现原有字段变化（日期为毫秒值）{'、'.join(changes)}。请在网页核对 {web_url}")
    if saved.get("description") != description:
        detail = f" {write_error}" if write_error else ""
        raise RuntimeError(f"迭代 {sprint_id} 的描述尚未核实，请在网页核对 {web_url}。{detail}")
    return "已补登记", saved


def main(argv=None, *, prog=None):
    parser = argparse.ArgumentParser(prog=prog, description=__doc__)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--project-id", type=resource_id, required=True, help="迭代所属的云效项目 ID")
    common.add_argument("--organization-id", type=resource_id, help="中心版组织 ID，默认使用本地 CLI 配置")
    common.add_argument("--branch", required=True, action="append", nargs="+", metavar="值",
                        help="应用名和 GitLab 分支链接，或应用名、仓库链接和分支名。可重复。")
    actions = parser.add_subparsers(dest="action", required=True)
    create = actions.add_parser("create", parents=[common], help="创建迭代并登记应用分支")
    create.add_argument("--name", required=True, help="迭代名称")
    create.add_argument("--start-date", type=date.fromisoformat, required=True, help="开始日期 YYYY-MM-DD")
    create.add_argument("--end-date", type=date.fromisoformat, required=True, help="结束日期 YYYY-MM-DD")
    create.add_argument("--owner", type=resource_id, required=True, action="append", help="云效负责人 ID，可重复")
    create.add_argument("--description", default="", help="本轮目标或原本要填写的迭代描述")
    register = actions.add_parser("register", parents=[common], help="给已有迭代补登记应用分支")
    register.add_argument("--sprint-id", type=resource_id, required=True, help="已有迭代 ID")
    args = parser.parse_args(argv)

    try:
        if args.action == "create" and (not args.name.strip() or args.start_date > args.end_date):
            raise ValueError("请填写迭代名称，并确保开始日期不晚于结束日期。")
        targets = registration_targets(args.branch)
        for project, branch in dict.fromkeys((target.project, target.branch) for target in targets):
            verify_branch(project, branch)
        with project_write_lock(args.project_id, args.organization_id):
            operation = create_sprint if args.action == "create" else register_branches
            status, sprint = operation(args, targets)
        result = {
            "status": status, "projectId": args.project_id, "sprintId": str(sprint["id"]), "name": sprint["name"],
            "url": sprint_url(args.project_id, str(sprint["id"])),
            "applications": [{
                "application": target.application, "repository": target.repository_url,
                "branch": target.branch, "branchUrl": target.branch_url,
            } for target in targets],
        }
        print(redact(json.dumps(result, ensure_ascii=False, indent=2)))
        return 0
    except (OSError, RuntimeError, ValueError) as error:
        print(redact(str(error)), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
