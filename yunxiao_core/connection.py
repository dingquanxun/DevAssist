"""Bind closeout and effort operations to the selected Projex organization."""


from . import desktop_auth
from .cli_io import cli_json
from .projex_cli import get_workitem as get, projex_json as call, resolve_reference
from .sprint_setup import project_write_lock as lock
from .workitem_context import WorkitemGraph
from .gateway import Base, Ledger


def parse(reference, org, project):
    return resolve_reference(reference, org, project, desktop_auth.setting(desktop_auth.REGION))


def resolve(reference, org, project):
    return WorkitemGraph(org).resolve_item(reference, project)


def url(item):
    from .sprint_query import workitem_record
    return workitem_record(item)["url"]


def current_user(org):
    cmd = ["aliyun", "devops", "base-get-user-by-token"]
    if org:
        cmd.extend(["--organization-id", org])
    user = cli_json(cmd, "查询当前登记账号")
    if not isinstance(user, dict) or not user.get("id"):
        raise RuntimeError("无法核实当前登记账号")
    return str(user["id"])


def relation_ids(key, org, kind):
    graph = WorkitemGraph(org)
    result = graph.relation_ids(key, kind)
    if not graph.complete:
        raise RuntimeError(" / ".join(graph.warnings))
    return result


_ALLOW_EMPTY_OPS = frozenset(
    {"update-workitem", "create-workitem-comment", "create-effort-record"}
)


def connect(reference, organization=None, project=None, done_name=None):
    ref, org, proj, _ = parse(reference, organization, project)
    item = resolve(ref, org, proj)
    canonical_id = str(item.get("id", "")).strip() if isinstance(item, dict) else ""
    if not canonical_id:
        raise ValueError("无法解析事项标识")
    return canonical_id, client(org, done_name)


def client(org, done_name=None):
    cls = Ledger if done_name is None else Base
    api = cls(
        lambda op, *a: call(op, *a, organization_id=org, allow_empty=op in _ALLOW_EMPTY_OPS),
        lambda key: get(key, org),
        lambda: current_user(org),
        lambda it: url(it),
        done_name="已完成" if done_name is None else done_name,
        relations=lambda key, kind: relation_ids(key, org, kind),
    )
    api.organization_id = org
    return api


def write_lock(api, item_id):
    if not item_id:
        raise ValueError("事项标识不能为空")
    return lock(f"item-{item_id}", api.organization_id)
