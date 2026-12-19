"""Read and update Projex resources through the local Yunxiao CLI."""

from urllib.parse import parse_qsl, quote, unquote, urlsplit

from . import desktop_auth
from .cli_io import cli_json, record_list
from .identifiers import RESOURCE_ID


PAGE_SIZE = 100
SEARCH_LIMIT = 10_000
CENTRAL_HOSTS = {"devops.aliyun.com", "openapi-rdc.aliyuncs.com"}
ITEM_QUERY_KEYS = ("openworkitemidentifier", "openworkitemid", "workitemidentifier", "workitemid", "workitem")
ITEM_FIELDS = (
    "id", "serialNumber", "subject", "categoryId", "space", "sprint",
    "parentId", "assignedTo", "workitemType", "status", "statusStageId",
)
EFFORT_FIELDS = {"预计工时", "实际工时", "预计工时汇总", "实际工时汇总"}


def projex_json(operation, *args, organization_id=None, context=None, allow_empty=False):
    command = ["aliyun", "devops", f"projex-{operation}", *args]
    if organization_id:
        command.extend(["--organization-id", organization_id])
    return cli_json(command, context or f"projex-{operation}", allow_empty=allow_empty)


def get_sprint(sprint_id, project_id, organization_id):
    context = f"迭代 {sprint_id}，项目 {project_id}"
    sprint = projex_json(
        "get-sprint", "--project-id", project_id, "--id", sprint_id,
        organization_id=organization_id, context=context,
    )
    if not isinstance(sprint, dict) or str(sprint.get("id")) != sprint_id:
        raise RuntimeError(f"{context} 返回了不同的迭代。")
    return sprint


def _route_id(segments, markers):
    for marker, value in zip(segments, segments[1:]):
        if marker.lower() in markers:
            return value
    return None


def resolve_reference(reference, organization_id, project_id, region_url):
    reference = reference.strip().strip("<>")
    region_host = urlsplit(region_url or "").netloc.lower()
    region_enabled = region_host and region_host not in CENTRAL_HOSTS
    linked_org = linked_project = input_url = None
    if "://" in reference:
        url = urlsplit(reference)
        host = url.netloc.lower()
        if url.scheme != "https" or host not in CENTRAL_HOSTS | {region_host} or not host:
            raise ValueError("请提供中心站或当前 CLI 已配置的 Region 站工作项 HTTPS 链接。")
        if region_enabled and host != region_host:
            raise ValueError("当前 CLI 指向 Region 站，请使用该站点的工作项链接。")

        fragment = urlsplit(url.fragment.lstrip("!"))
        fragment_query = fragment.query if fragment.path.startswith("/") else url.fragment.lstrip("?")
        parameters = dict(parse_qsl(url.query) + parse_qsl(fragment_query))
        parameters = {key.lower(): value for key, value in parameters.items()}
        path = url.path + (fragment.path if fragment.path.startswith("/") else "")
        segments = [unquote(part) for part in path.split("/") if part]
        reference = next((parameters[key] for key in ITEM_QUERY_KEYS if parameters.get(key)), None)
        reference = reference or _route_id(segments, {"workitem", "workitems"})
        linked_org = parameters.get("organizationid") or _route_id(segments, {"organization", "organizations"})
        linked_project = parameters.get("projectid") or _route_id(segments, {"project", "projects"})
        input_url = url.geturl()

    if not reference or not RESOURCE_ID.fullmatch(reference):
        raise ValueError("未找到工作项 ID。请提供工作项分享链接、页面编号或内部 ID。")
    if organization_id and linked_org and organization_id != linked_org:
        raise ValueError("链接中的组织 ID 与 --organization-id 不一致。")
    organization_id = None if region_enabled else organization_id or linked_org
    project_id = project_id or linked_project
    if any(value and not RESOURCE_ID.fullmatch(value) for value in (organization_id, project_id)):
        raise ValueError("组织或项目 ID 格式无效。")
    return reference, organization_id, project_id, input_url


def get_workitem(reference, organization_id):
    context = f"work item {reference}"
    item = projex_json("get-workitem", "--id", reference, organization_id=organization_id, context=context)
    if not isinstance(item, dict) or not item.get("id"):
        raise RuntimeError(f"{context}: expected a work item with an ID")
    actual_id = str(item["id"])
    serial = str(item.get("serialNumber") or "")
    if reference.casefold() not in (actual_id.casefold(), serial.casefold()):
        raise RuntimeError(f"{context}: returned a different work item")
    return item


def related_records(organization_id, operation, item_id, warnings, *args):
    context = f"{operation} for {item_id}" + (f" ({args[-1]})" if args else "")
    try:
        payload = projex_json(operation, "--id", item_id, *args, organization_id=organization_id, context=context)
        return record_list(payload, context)
    except RuntimeError as error:
        warnings.append(str(error))
        return []


def sprint_pages(project_id, organization_id, *, name=None, status=None):
    filters = []
    if name is not None:
        filters.append(f"--name={name}")
    if status is not None:
        filters.extend(["--status", status])
    seen = set()
    for page in range(1, SEARCH_LIMIT // PAGE_SIZE + 1):
        context = f"项目 {project_id} 的迭代，第 {page} 页"
        rows = record_list(projex_json(
            "list-sprints", "--id", project_id, "--page", str(page), "--per-page", str(PAGE_SIZE), *filters,
            organization_id=organization_id, context=context,
        ), context)
        ids = {str(row["id"]) for row in rows if row.get("id")}
        if len(ids) != len(rows) or (ids and ids <= seen):
            raise RuntimeError(f"{context} 返回了缺少标识或重复的记录。")
        yield [row for row in rows if str(row["id"]) not in seen]
        seen.update(ids)
        if len(rows) < PAGE_SIZE:
            return
    raise RuntimeError(f"项目 {project_id} 的迭代查询达到分页上限。")


def projex_web_root():
    endpoint = desktop_auth.setting(desktop_auth.REGION)
    if endpoint:
        host = urlsplit(endpoint if "://" in endpoint else f"https://{endpoint}").netloc
        if host and host.lower() != "openapi-rdc.aliyuncs.com":
            return f"https://{host}"
    return "https://devops.aliyun.com"


def sprint_url(project_id, sprint_id=None):
    overview = f"{projex_web_root()}/projex/project/{quote(project_id, safe='')}/sprint"
    return f"{overview}/{quote(sprint_id, safe='')}" if sprint_id else overview


def workitem_pages(space_type, space_id, category, organization_id):
    seen = set()
    for page in range(1, SEARCH_LIMIT // PAGE_SIZE + 1):
        context = f"{space_type} {space_id}, page {page}"
        payload = projex_json(
            "search-workitems", "--space-type", space_type, "--space-id", space_id,
            "--category", category, "--page", str(page), "--per-page", str(PAGE_SIZE),
            "--order-by", "gmtCreate", "--sort", "asc", organization_id=organization_id, context=context,
        )
        items = record_list(payload, context)
        if any(not item.get("id") for item in items):
            raise RuntimeError(f"{context}: expected work items with IDs")
        page_ids = {str(item["id"]) for item in items}
        if items and page_ids <= seen:
            raise RuntimeError(f"{space_type} {space_id}: repeated work item page {page}")
        seen.update(page_ids)
        yield items
        if len(items) < PAGE_SIZE:
            return
    raise RuntimeError(f"{space_type} {space_id}: reached the {SEARCH_LIMIT}-item search limit")


def summarize_item(item):
    summary = {key: item[key] for key in ITEM_FIELDS if key in item}
    effort = [
        field for field in item.get("customFieldValues") or []
        if field.get("fieldName") in EFFORT_FIELDS
    ]
    if effort:
        summary["customFieldValues"] = effort
    return summary
