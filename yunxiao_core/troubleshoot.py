"""Read scoped runtime evidence. Production queries default to Elasticsearch."""

import argparse
import csv
from datetime import datetime, timedelta
from functools import partial
import getpass
import re
import sys
from zipfile import BadZipFile
import zlib

from . import diagnostic_sources as sources
from .cli_io import redact, safe_json
from .diagnostic_logs import ENVIRONMENTS, IDS, Timeline, label, read_log, timestamp


def _parser(prog):
    parser = argparse.ArgumentParser(prog=prog, allow_abbrev=False,
                                     description="按环境、时间和请求标识还原应用日志与 Langfuse 时间线")
    parser.add_argument("--env", required=True, help="uat、test 或 production，支持 prod")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--sources", action="store_true", help="只查看本环境已配置的入口，不查凭据")
    mode.add_argument("--configure", choices=sources.SERVICES, help="在个人终端验证并保存本环境的只读账号")
    mode.add_argument("--clear", choices=sources.SERVICES, help="移除本环境的本机账号")
    parser.add_argument("--log", action="append", default=[], help="下载的日志、JSON、JSONL、CSV、gz 或 zip，可重复")
    parser.add_argument("--pod", action="append", default=[], help="用本环境的 kubectl logs 读取指定 Pod，可重复")
    parser.add_argument("--container", help="指定容器名")
    parser.add_argument("--previous", action="store_true", help="读取该容器上一次运行的日志")
    parser.add_argument("--es", action="store_true", help="只读查询 Elasticsearch，生产未指定来源时默认使用，需一个标识或应用名")
    parser.add_argument("--langfuse", action="store_true", help="查询 Langfuse 的 trace 或 session")
    parser.add_argument("--start", help="起始时间，含时区，例如 2026-12-22T09:00:00+08:00")
    parser.add_argument("--end", help="结束时间，不含此刻。在线查询必须同时指定起止时间")
    parser.add_argument("--log-zone", help="为不带时区的日志指定偏移，例如 +08:00")
    parser.add_argument("--limit", type=int, default=50, help="时间线最多展示的事件数，1 到 200")
    match = parser.add_mutually_exclusive_group()
    for key in (*IDS, "app"):
        match.add_argument("--" + key.replace("Id", "-id"), dest=key, help=f"精确匹配 {key}")
    return parser


def _query(args, env):
    if not 1 <= args.limit <= 200:
        raise sources.SourceError("--limit 应为 1 到 200。")
    if not (args.log or args.es or args.pod or args.langfuse):
        if env != "production":
            raise sources.SourceError("请选择 --log、--pod、--es 或 --langfuse。")
        args.es = True
    if (args.previous or args.container is not None) and not args.pod:
        raise sources.SourceError("--container 和 --previous 只适用于 --pod。")
    if any(not sources.KUBE_NAME.fullmatch(pod) for pod in args.pod):
        raise sources.SourceError("无效的 Pod 名称。")
    zone = None
    if args.log_zone is not None:
        if not re.fullmatch(r"[+-](?:[01]\d|2[0-3]):[0-5]\d", args.log_zone):
            raise sources.SourceError("--log-zone 应为 +08:00 一类的时区偏移。")
        zone = datetime.fromisoformat("2000-01-01T00:00:00" + args.log_zone).tzinfo
    start, end = timestamp(args.start), timestamp(args.end)
    online = args.es or args.pod or args.langfuse
    if online or args.start is not None or args.end is not None:
        if not start or not end or start >= end:
            raise sources.SourceError("请同时提供带时区的 --start 和 --end，结束时间须晚于开始时间。")
        if online and end - start > timedelta(days=1):
            raise sources.SourceError("请将单次在线查询缩小到 24 小时以内。")
    selector = next(((key, getattr(args, key)) for key in (*IDS, "app") if getattr(args, key) is not None), None)
    if selector and not label(selector[1]):
        raise sources.SourceError("标识或应用名无效，请只填写单个标识。")
    if (args.es or args.langfuse) and not selector:
        raise sources.SourceError("在线检索需要精确的请求、链路等标识，Elasticsearch 也可用 --app。")
    if args.langfuse and selector[0] not in ("traceId", "sessionId"):
        raise sources.SourceError("Langfuse 请使用 --trace-id 或 --session-id。")
    timeline = Timeline(env, selector, start, end, zone, args.limit)

    def collect(name, reader):
        try:
            timeline.source(name, reader)
        except sources.SourceError as exc:
            timeline.sources[-1]["error"] = str(exc)
        except (OSError, EOFError, BadZipFile, zlib.error, csv.Error, RuntimeError, ValueError, TypeError, AttributeError):
            timeline.sources[-1]["error"] = "无法读取，请核对文件、数据格式和本环境配置。"

    es_reader = partial(sources.read_es, env, selector, start, end)
    if args.es and env == "production":
        collect("elasticsearch", es_reader)
    for i, path in enumerate(args.log, 1):
        collect(f"log{i}", partial(read_log, path))
    for pod in args.pod:
        collect("previous/" + pod if args.previous else "pod/" + pod,
                partial(sources.read_pod, env, pod, args.container, args.previous, start))
    if args.es and env != "production":
        collect("elasticsearch", es_reader)
    if args.langfuse:
        collect("langfuse", partial(sources.read_langfuse, env, selector, start, end))
    return timeline.report()


def main(argv=None, *, prog=None):
    args = _parser(prog).parse_args(argv)
    env = ENVIRONMENTS.get(args.env.casefold())
    try:
        if not env:
            raise sources.SourceError("请明确选择 uat、test 或 production。")
        if args.sources or args.configure or args.clear:
            if args.log or args.es or args.pod or args.langfuse:
                raise sources.SourceError("查看或配置入口不能与查询同时执行。")
            result = (sources.describe(env) if args.sources else
                      sources.configure(env, args.configure or args.clear, bool(args.clear)))
        else:
            result = _query(args, env)
    except sources.SourceError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (ValueError, TypeError, AttributeError, OSError, RuntimeError, KeyboardInterrupt, EOFError,
            getpass.GetPassWarning):
        print("操作未完成，请检查当前环境的配置、终端及系统凭据库。", file=sys.stderr)
        return 1
    print(safe_json(result, redact))
    return 1 if result.get("status") == "unavailable" else 0
