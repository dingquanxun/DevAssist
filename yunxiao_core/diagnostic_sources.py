"""Explicit per-environment routes for Kubernetes, Elasticsearch and Langfuse reads."""

import base64
import getpass
from http.client import HTTPException
from io import BytesIO
import json
import re
import subprocess
import sys
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, build_opener
import warnings

from .credential_store import diagnostic_credential
from .diagnostic_logs import ENVIRONMENTS, IDS, field, label, read_lines, utc
from .service_http import DirectRequests
from .settings import HOSTNAME, settings


SERVICES = ("elasticsearch", "langfuse")
KUBE_NAME = re.compile(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?\Z")
ES_FIELD = re.compile(r"[a-zA-Z_@][a-zA-Z0-9_.@-]{0,127}\Z")
MAX_RESPONSE = 8 * 1024 * 1024
MAX_HITS = 500


class SourceError(RuntimeError):
    """An error message suitable for display, with no untrusted response body."""


def _https(value):
    if not isinstance(value, str) or not value.isascii() or not value.isprintable() or " " in value:
        raise SourceError("请在团队配置填写 HTTPS 根地址。")
    url = urlsplit(value)
    if (url.scheme != "https" or not HOSTNAME.fullmatch(url.hostname or "") or url.username is not None
            or url.query or url.fragment or not re.fullmatch(r"[/a-zA-Z0-9._-]*", url.path)
            or any(segment in (".", "..") for segment in url.path.split("/"))
            or url.netloc.lower() != url.hostname + (f":{url.port}" if url.port else "")):
        raise SourceError("需要不含账号、参数或片段的 HTTPS 根地址。")
    return value.rstrip("/")


def profile(env):
    routes = settings().troubleshooting
    cfg = routes.get(env, {}) if isinstance(routes, dict) else None
    if not isinstance(cfg, dict):
        raise SourceError("请检查团队配置中的 troubleshooting 环境映射。")
    return cfg


def describe(env):
    cfg = profile(env)
    result = {"environment": env}
    if env == "production":
        result["defaultSource"] = "elasticsearch"
    if cfg.get("kubernetes"):
        kube = cfg["kubernetes"]
        if not isinstance(kube, dict):
            raise SourceError("请核对 kubernetes 配置。")
        result["kubernetes"] = {key: kube[key] for key in ("context", "namespace")
                                if isinstance(kube.get(key), str) and kube[key].isprintable()}
        if "adminUrl" in kube:
            result["kubernetes"]["adminUrl"] = _https(kube["adminUrl"])
    if "kibanaUrl" in cfg:
        result["kibanaUrl"] = _https(cfg["kibanaUrl"])
    for service in SERVICES:
        if service in cfg:
            result[service] = {"url": _https(cfg[service].get("url"))}
    return result


def read_pod(env, pod, container, previous, start, emit, counts):
    cfg = profile(env).get("kubernetes", {})
    context, namespace = cfg.get("context"), cfg.get("namespace")
    if (not isinstance(context, str) or not context.isprintable() or not context.strip()
            or not isinstance(namespace, str) or not KUBE_NAME.fullmatch(namespace)
            or not KUBE_NAME.fullmatch(pod) or (container is not None and not KUBE_NAME.fullmatch(container))):
        raise SourceError("请核对当前环境的 Kubernetes context、namespace 及 Pod 和容器名。")
    args = ["kubectl", f"--context={context}", f"--namespace={namespace}", "--request-timeout=20s",
            "logs", pod, "--timestamps=true", f"--limit-bytes={MAX_RESPONSE}", f"--since-time={utc(start)}"]
    if container:
        args.append(f"--container={container}")
    if previous:
        args.append("--previous")
    try:
        proc = subprocess.run(args, capture_output=True, stdin=subprocess.DEVNULL, timeout=25, check=False)
    except FileNotFoundError:
        raise SourceError("本机没有 kubectl，可改用集群管理页下载的日志。") from None
    except subprocess.TimeoutExpired:
        raise SourceError("kubectl logs 超时，请缩小范围或检查集群连接。") from None
    if proc.returncode:
        raise SourceError("kubectl logs 读取失败，请核对集群、容器、实例及 pods/log 读取权限。")
    if len(proc.stdout) >= MAX_RESPONSE:
        counts["truncated"] += 1
    read_lines(BytesIO(proc.stdout), emit, counts)


def service_config(env, service):
    raw = profile(env).get(service)
    if not isinstance(raw, dict):
        raise SourceError(f"缺少 troubleshooting.{env}.{service} 配置。")
    cfg = {**raw, "url": _https(raw.get("url"))}
    if "environment" in cfg:
        tag = label(cfg["environment"]) if isinstance(cfg["environment"], str) else None
        if not tag or ENVIRONMENTS.get(tag.casefold(), env) != env:
            raise SourceError("数据源环境标签无效或与所选环境冲突。")
    if service == "elasticsearch":
        if not isinstance(cfg.get("index"), str) or not re.fullmatch(r"[a-z0-9][a-z0-9._-]*\*?", cfg["index"]):
            raise SourceError("请配置当前环境专用的索引或带固定前缀的索引模式。")
        fields = cfg.get("fields", {})
        if (not isinstance(fields, dict) or set(fields) - {*IDS, "time", "env", "app"}
                or any(not isinstance(v, str) or not ES_FIELD.fullmatch(v) for v in fields.values())
                or ("env" in fields) != ("environment" in cfg)):
            raise SourceError("请核对 Elasticsearch fields 映射，env 和 environment 必须同时配置。")
        if "username" in cfg and (not isinstance(cfg["username"], str) or not cfg["username"].strip()
                                  or not cfg["username"].isprintable() or ":" in cfg["username"]):
            raise SourceError("请核对 Elasticsearch 用户名。")
    else:
        if type(cfg.get("apiVersion", 2)) is not int or cfg.get("apiVersion", 2) not in (1, 2):
            raise SourceError("Langfuse apiVersion 应为 1 或 2。")
        key = "publicKey" if cfg.get("apiVersion") == 1 else "projectId"
        if not isinstance(cfg.get(key), str) or not label(cfg[key]) or not cfg.get("environment"):
            raise SourceError(f"请设置当前 Langfuse 项目的 {key} 和 environment。")
    return cfg


def _request(service, cfg, secret, route, payload=None):
    user = cfg.get("username") if service == "elasticsearch" else cfg.get("publicKey")
    headers = {"Accept": "application/json"}
    if service == "langfuse" and cfg.get("apiVersion", 2) == 2:
        headers["langfuse-project-id"] = cfg["projectId"]
        auth = "Bearer " + secret
    elif user:
        auth = "Basic " + base64.b64encode(f"{user}:{secret}".encode()).decode("ascii")
    else:
        auth = "ApiKey " + secret
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode()
    req = Request(cfg["url"] + route, headers=headers, data=data)
    req.add_unredirected_header("Authorization", auth)
    try:
        with build_opener(DirectRequests()).open(req, timeout=15) as response:
            raw = response.read(MAX_RESPONSE + 1)
        if len(raw) > MAX_RESPONSE:
            raise SourceError("响应超过 8 MiB，请缩小时间范围。")
        result = json.loads(raw)
        encoded = json.dumps(result, ensure_ascii=False)
        if not isinstance(result, dict) or any(s in encoded for s in (secret, auth.partition(" ")[2])):
            raise SourceError("拒绝显示格式异常或含凭据的响应。")
        return result
    except HTTPError as exc:
        raise SourceError(f"查询返回 HTTP {exc.code}，请核对版本、地址及读取权限。") from None
    except (OSError, HTTPException, ValueError, RecursionError):
        raise SourceError("读取服务失败，请核对网络、HTTPS 和接口格式。") from None


def _binding(cfg):
    return {k: cfg[k] for k in ("url", "index", "username", "apiVersion", "projectId", "publicKey", "environment", "fields")
            if k in cfg}


def configure(env, service, clear):
    if not sys.stdin.isatty():
        raise SourceError("请本人在交互终端配置或删除凭据。")
    if clear:
        diagnostic_credential("delete", service=service, environment=env)
        return {"environment": env, "service": service, "status": "cleared"}
    cfg = service_config(env, service)
    print(f"请核对 {env} {service} {cfg['url']}，验证通过后会更新本机凭据。", file=sys.stderr)
    prompt = ("Langfuse Secret Key" if service == "langfuse" else
              "Elasticsearch 密码" if "username" in cfg else "Elasticsearch 编码后的 API Key")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        secret = getpass.getpass(prompt + "（隐藏输入） ")
    if not secret or not secret.isprintable() or not secret.isascii():
        raise SourceError("凭据无效，未保存。")
    if service == "elasticsearch":
        res = _request(service, cfg, secret, f"/{cfg['index']}/_search",
                       {"size": 0, "query": {"match_none": {}}})
        valid = isinstance(res.get("hits"), dict) and res.get("_shards", {}).get("successful", 0) > 0
    else:
        res = _request(service, cfg, secret, "/api/public/projects")
        valid = any(isinstance(row, dict) and row.get("id") and (
            cfg.get("apiVersion") == 1 or row["id"] == cfg["projectId"]) for row in res.get("data", []))
    if not valid:
        raise SourceError("未能验证所选环境的账号与访问范围，未保存。")
    record = json.dumps({"binding": _binding(cfg), "secret": secret}).encode()
    diagnostic_credential("write", record, service=service, environment=env)
    return {"environment": env, "service": service, "status": "saved"}


def _secret(env, service, cfg):
    try:
        saved = json.loads(diagnostic_credential("read", service=service, environment=env))
        if (isinstance(saved, dict) and saved.get("binding") == _binding(cfg)
                and isinstance(saved.get("secret"), str) and saved["secret"]):
            return saved["secret"]
    except (RuntimeError, ValueError, TypeError):
        pass
    raise SourceError(f"凭据不可读或访问范围已变化。请解锁凭据库或运行 troubleshoot --env {env} --configure {service}。")


def read_es(env, selector, start, end, emit, counts):
    cfg = service_config(env, "elasticsearch")
    fields = cfg.get("fields", {})
    time_key = fields.get("time", "@timestamp")
    key, value = selector
    target = fields.get(key, "service.name" if key == "app" else IDS[key][0])
    filters = [{"range": {time_key: {"gte": utc(start), "lt": utc(end)}}}, {"term": {target: value}}]
    if "env" in fields:
        filters.append({"term": {fields["env"]: cfg["environment"]}})
    body = {"query": {"bool": {"filter": filters}}, "size": MAX_HITS,
            "sort": [{time_key: "asc"}], "track_total_hits": MAX_HITS + 1,
            "_source": {"excludes": ["*body*", "*headers*", "*password*", "*token*", "input", "output"]}}
    result = _request("elasticsearch", cfg, _secret(env, "elasticsearch", cfg),
                      f"/{cfg['index']}/_search", body)
    hits = result.get("hits", {})
    if not isinstance(hits, dict) or not isinstance(hits.get("hits"), list):
        raise SourceError("Elasticsearch 返回的命中列表无效。")
    total = hits.get("total")
    inexact = isinstance(total, dict) and total.get("relation") != "eq"
    if isinstance(total, dict):
        total = total.get("value")
    if (inexact or (type(total) is int and total > len(hits["hits"]))
            or (total is None and len(hits["hits"]) >= MAX_HITS)):
        counts["truncated"] += 1
    shards = result.get("_shards", {})
    if result.get("timed_out") or shards.get("failed") or shards.get("total") == 0:
        counts["partial"] += 1
    for i, hit in enumerate(hits["hits"], 1):
        doc = hit.get("_source") if isinstance(hit, dict) else None
        if not isinstance(doc, dict):
            counts["unparsed"] += 1
            continue
        tag = None
        if "env" in fields:
            tag = field(doc, fields["env"].removesuffix(".keyword"))
            if tag != cfg["environment"]:
                counts["otherEnvironment"] += 1
                continue
        doc = dict(doc)
        for dest, name in fields.items():
            val = field(doc, name.removesuffix(".keyword"))
            if dest != "env" and val is not None:
                doc["@timestamp" if dest == "time" else dest] = val
        emit(doc, label(hit.get("_id")) or f"#{i}", verified_tag=tag.casefold() if tag else None)


def read_langfuse(env, selector, start, end, emit, counts):
    cfg = service_config(env, "langfuse")
    v1 = cfg.get("apiVersion") == 1
    key, value = selector
    if key != "traceId" and (v1 or key != "sessionId"):
        raise SourceError("Langfuse 需要 --trace-id，v2 也可用 --session-id。")
    secret = _secret(env, "langfuse", cfg)
    route = "/api/public/observations" if v1 else "/api/public/v2/observations"
    params = {key: value, "environment": cfg["environment"], "fromStartTime": utc(start),
              "toStartTime": utc(end), "limit": 100}
    if not v1:
        params["fields"] = "core,basic"
    for page in range(1, 6):
        if v1:
            params["page"] = page
        result = _request("langfuse", cfg, secret, route + "?" + urlencode(params))
        rows, meta = result.get("data"), result.get("meta")
        if not isinstance(rows, list) or not isinstance(meta, dict):
            raise SourceError("Langfuse 返回的观测记录或分页信息无效。")
        for i, row in enumerate(rows, 1):
            if not isinstance(row, dict) or row.get(key) != value:
                counts["partial"] += 1
                continue
            if row.get("environment") != cfg["environment"]:
                counts["otherEnvironment"] += 1
                continue
            emit(row, label(row.get("id")) or f"{page}/#{i}", verified_tag=cfg["environment"].casefold())
        if v1:
            if type(meta.get("totalPages")) is not int:
                counts["partial"] += 1
                return
            if page >= meta["totalPages"]:
                return
        else:
            if not meta.get("cursor"):
                return
            params["cursor"] = meta["cursor"]
    counts["truncated"] += 1
