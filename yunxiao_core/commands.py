from __future__ import annotations

import argparse
from typing import Any, Sequence

from .closeout import run
from .cli_io import redact, safe_json
from .connection import connect, write_lock
from .effort import EffortError, audit, reconcile

DEFAULT_INCLUDES = ("ASSOCIATED", "DEPEND_ON")
INCLUDE_CHOICES = ("ASSOCIATED", "DEPEND_ON", "DEPENDED_BY")


class _SafeParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise ValueError("命令行参数无效")


def _emit(payload: Any) -> None:
    print(safe_json(payload, redact))


def _add_common_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("workitem")
    parser.add_argument("--organization-id", default=None)
    parser.add_argument("--project", default=None)


def _handle_error(exc: Exception) -> int:
    _emit({"status": "failed", "error": str(exc)})
    return 1


def closeout_main(argv: Sequence[str] | None = None, *, prog: str | None = None) -> int:
    parser = _SafeParser(prog=prog, allow_abbrev=False)
    _add_common_args(parser)
    parser.add_argument("--done-name", default="已完成")
    parser.add_argument("--include", action="append", choices=INCLUDE_CHOICES, default=None)
    parser.add_argument("--apply", metavar="PARENT_ID", help="仅更新预检通过的指定父项，省略时不写入")
    parser.add_argument("--summary", help="获准发布到该父项的总结正文")
    try:
        args = parser.parse_args(argv)
        if args.apply and not (args.summary or "").strip():
            raise ValueError("关单时需要已授权的总结正文")
        if args.summary is not None and not args.apply:
            raise ValueError("使用 --summary 时必须同时提供 --apply")
        policies = tuple(dict.fromkeys(args.include)) if args.include else DEFAULT_INCLUDES
        canonical_id, api = connect(args.workitem, args.organization_id, args.project, args.done_name)
        if args.apply:
            with write_lock(api, args.apply):
                report = run(api, canonical_id, policies=policies, apply_id=args.apply, summary=args.summary)
        else:
            report = run(api, canonical_id, policies=policies, apply_id=None, summary=None)
        _emit(report)
        if not args.apply:
            return 0
        op = report.get("operation") if isinstance(report, dict) else None
        return 0 if isinstance(op, dict) and op.get("status") == "completed" else 1
    except (OSError, ValueError, RuntimeError, EffortError) as exc:
        return _handle_error(exc)


def _reconcile_kwargs(args: argparse.Namespace) -> dict[str, Any]:
    return {
        "personal_target": args.personal_target,
        "task_target": args.task_target,
        "estimate_actual": args.estimate_actual,
        "date": args.date,
        "description": args.description,
    }


def effort_main(argv: Sequence[str] | None = None, *, prog: str | None = None) -> int:
    parser = _SafeParser(prog=prog, allow_abbrev=False)
    _add_common_args(parser)
    parser.add_argument("--also", action="append", default=None)
    parser.add_argument("--personal-target", help="本人对该工作项的累计目标小时数")
    parser.add_argument("--date", default=None)
    parser.add_argument("--description", default=None)
    parser.add_argument("--task-target", help="整个工作项的累计目标小时数")
    parser.add_argument("--estimate-actual", help="实际投入估算，仅用于对账")
    parser.add_argument("--plan-hours", help="拟写入预计工时字段的值")
    parser.add_argument("--apply", action="store_true", help="执行指定计划值或本人补登，默认预览")
    try:
        args = parser.parse_args(argv)
        has_reconcile = any(v is not None for v in (args.personal_target, args.task_target, args.estimate_actual))
        has_plan = args.plan_hours is not None
        has_write_params = has_reconcile or has_plan
        if args.also and (has_write_params or args.apply or args.date is not None or args.description is not None):
            raise ValueError("--also 仅允许只读审计")
        if not has_write_params:
            if args.apply or args.date is not None or args.description is not None:
                raise ValueError("未提供补登或计划工时参数")
            canonical_id, api = connect(args.workitem, args.organization_id, args.project, None)
            ids = [canonical_id]
            for reference in args.also or []:
                other, other_api = connect(reference, api.organization_id, args.project, None)
                if other_api.organization_id != api.organization_id:
                    raise ValueError("不能合并不同组织的工时")
                if other not in ids:
                    ids.append(other)
            _emit(audit(api, ids))
            return 0
        if args.apply and args.personal_target is not None and not (args.date and args.description and args.description.strip()):
            raise ValueError("个人登记需要日期和说明")
        if args.apply and has_reconcile and args.personal_target is None:
            raise ValueError("仅提供任务目标时不允许写入")
        canonical_id, api = connect(args.workitem, args.organization_id, args.project, None)
        rec_kw = _reconcile_kwargs(args)
        if has_plan and has_reconcile:
            plan_pre = api.update_plan(canonical_id, args.plan_hours, apply=False)
            rec_pre = reconcile(api, canonical_id, **rec_kw, apply=False)
            if not args.apply:
                ok = plan_pre.get("status") != "failed" and rec_pre.get("status") != "failed"
                _emit({"workitem": canonical_id, "mode": "preview", "plan": plan_pre, "reconcile": rec_pre})
                return 0 if ok else 1
            if plan_pre.get("status") == "failed" or rec_pre.get("status") == "failed":
                _emit({"workitem": canonical_id, "mode": "apply", "status": "failed", "plan": plan_pre, "reconcile": rec_pre})
                return 1
            with write_lock(api, canonical_id):
                plan_res = api.update_plan(canonical_id, args.plan_hours, apply=True)
                if plan_res.get("status") not in ("updated", "skipped"):
                    _emit({
                        "workitem": canonical_id,
                        "mode": "apply",
                        "status": "failed",
                        "plan": plan_res,
                        "reconcile": {"status": "skipped", "reason": "计划变更失败，未继续执行工时登记"},
                    })
                    return 1
                try:
                    rec_res = reconcile(api, canonical_id, **rec_kw, apply=True)
                except (EffortError, ValueError, RuntimeError) as error:
                    rec_res = {"status": "failed", "error": str(error)}
            ok = rec_res.get("status") in ("written", "skipped")
            _emit({"workitem": canonical_id, "mode": "apply", "status": "completed" if ok else "failed", "plan": plan_res, "reconcile": rec_res})
            return 0 if ok else 1
        if has_plan:
            if args.apply:
                with write_lock(api, canonical_id):
                    res = api.update_plan(canonical_id, args.plan_hours, apply=True)
                _emit(res)
                return 0 if res.get("status") in ("updated", "skipped") else 1
            res = api.update_plan(canonical_id, args.plan_hours, apply=False)
            _emit(res)
            return 0 if res.get("status") != "failed" else 1
        if args.apply:
            with write_lock(api, canonical_id):
                res = reconcile(api, canonical_id, **rec_kw, apply=True)
            _emit(res)
            return 0 if res.get("status") in ("written", "skipped") else 1
        res = reconcile(api, canonical_id, **rec_kw, apply=False)
        _emit(res)
        return 0 if res.get("status") != "failed" else 1
    except (OSError, ValueError, RuntimeError, EffortError) as exc:
        return _handle_error(exc)
