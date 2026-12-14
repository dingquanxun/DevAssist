"""Read Jenkins build records and match their Git checkouts to sprint branches."""

import argparse
import base64
import json
import os
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .cli_io import redact, record_list
from .gitlab_context import COMMIT_ID, gitlab_remote_project


BUILD_HISTORY_LIMIT = 50
BUILD_FIELDS = "number,result,building,timestamp"
BRANCH_FIELDS = f"{BUILD_FIELDS},actions[remoteUrls,lastBuiltRevision[SHA1,branch[name]]]"
MULTIBRANCH_PROJECT = "org.jenkinsci.plugins.workflow.multibranch.WorkflowMultiBranchProject"
JOB_ROUTE = re.compile(r"(?:/view/[^/]+)*((?:/job/[^/]+)+)\Z")


def https_url(value, name):
    parts = urlsplit(value.strip() if isinstance(value, str) else "")
    if (parts.scheme != "https" or not parts.hostname or parts.username is not None
            or parts.password is not None or parts.query or parts.fragment):
        raise ValueError(f"{name}必须是直接的 Jenkins HTTPS 地址。")
    return parts


def server(parts):
    return parts.hostname, parts.port or 443


class DirectRequests(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def branch_name(ref):
    if not isinstance(ref, str):
        return None
    if ref.startswith("refs/remotes/"):
        return ref.removeprefix("refs/remotes/").partition("/")[2]
    if ref.startswith("refs/heads/"):
        return ref.removeprefix("refs/heads/")
    return ref.removeprefix("origin/")


def matching_revisions(build, project, branch):
    revisions = set()
    for action in build.get("actions") or []:
        if not isinstance(action, dict):
            continue
        remotes = action.get("remoteUrls")
        if not isinstance(remotes, list) or {gitlab_remote_project(remote) for remote in remotes} != {project}:
            continue
        revision = action.get("lastBuiltRevision")
        refs = revision.get("branch") if isinstance(revision, dict) else None
        if isinstance(refs, list) and any(branch_name(ref.get("name")) == branch for ref in refs if isinstance(ref, dict)):
            commit = str(revision.get("SHA1") or "").lower()
            revisions.add(commit if COMMIT_ID.fullmatch(commit) else None)
    return revisions


def build_record(job_url, build):
    number = build.get("number")
    if type(number) is not int or number < 1:
        raise RuntimeError("Jenkins 返回的记录缺少有效的构建号。")
    return {"jobUrl": job_url + "/", "url": f"{job_url}/{number}/",
            **{field: build.get(field) for field in BUILD_FIELDS.split(",")}}


class JenkinsClient:
    def __init__(self, root, user, token):
        self.root = https_url(root, "JENKINS_URL")
        self.server = server(self.root)
        self.authorization = "Basic " + base64.b64encode(f"{user}:{token}".encode()).decode("ascii")
        self.opener = build_opener(DirectRequests())

    @classmethod
    def from_environment(cls):
        root = os.environ.get("JENKINS_URL")
        user = os.environ.get("JENKINS_USER") or os.environ.get("JENKINS_USERNAME")
        token = os.environ.get("JENKINS_API_TOKEN") or os.environ.get("JENKINS_TOKEN")
        if not (root and user and token):
            raise ValueError("请在当前执行环境中设置 JENKINS_URL、JENKINS_USER 和 JENKINS_API_TOKEN。")
        return cls(root, user, token)

    def job_url(self, value):
        parts = https_url(value, "Jenkins Job 链接")
        prefix = self.root.path.rstrip("/")
        path = parts.path.rstrip("/")
        match = JOB_ROUTE.fullmatch(path.removeprefix(prefix)) if path.startswith(prefix) else None
        if (server(parts) != self.server or not match
                or any(unquote(segment) in {".", ".."} for segment in path.split("/"))):
            raise ValueError("请提供 JENKINS_URL 对应实例中的 Jenkins Job 页面链接。")
        return self.root.geturl().rstrip("/") + match[1]

    def _read(self, page, tree):
        query = urlencode({"tree": tree})
        request = Request(f"{page}/api/json?{query}", headers={"Accept": "application/json"})
        request.add_unredirected_header("Authorization", self.authorization)
        try:
            with self.opener.open(request, timeout=10) as response:
                payload = json.load(response)
        except HTTPError as error:
            raise RuntimeError(f"Jenkins REST API 返回 HTTP {error.code}，请核对 Job 链接和账号读取权限。") from error
        except (URLError, OSError) as error:
            raise RuntimeError("无法连接 Jenkins REST API，请核对实例地址、网络和 HTTPS 配置。") from error
        except ValueError as error:
            raise RuntimeError("Jenkins REST API 响应无法解析为 JSON。") from error
        if not isinstance(payload, dict):
            raise RuntimeError("Jenkins REST API 返回的 JSON 对象格式无效。")
        return payload

    def build(self, job_url, number=None):
        if number is not None and (type(number) is not int or number < 1):
            raise ValueError("构建号必须是正整数。")
        job = self.job_url(job_url)
        record = build_record(job, self._read(f"{job}/{number or 'lastBuild'}", BUILD_FIELDS))
        if number is not None and record["number"] != number:
            raise RuntimeError("Jenkins 返回了不同的构建号。")
        return record

    def branch_build(self, job_url, project, branch):
        job = self.job_url(job_url)
        fields = f"builds[{BRANCH_FIELDS}]{{0,{BUILD_HISTORY_LIMIT}}}"
        payload = self._read(job, f"{fields},jobs[name,url]")
        if payload.get("_class") == MULTIBRANCH_PROJECT:
            children = record_list(payload.get("jobs"), "Jenkins 分支 Job")
            matches = [child for child in children
                       if isinstance(child.get("name"), str) and unquote(child["name"]) == branch]
            if len(matches) != 1:
                raise RuntimeError(f"Jenkins 多分支流水线中未找到唯一的 {branch} Job。")
            child_job = self.job_url(matches[0].get("url") or "")
            if not child_job.startswith(f"{job}/job/"):
                raise RuntimeError("Jenkins 返回的分支 Job 不在指定流水线中。")
            job = child_job
            payload = self._read(job, fields)
        builds = record_list(payload.get("builds"), "Jenkins Job 构建列表")
        for build in builds:
            revisions = matching_revisions(build, project, branch)
            if revisions:
                commit = next(iter(revisions)) if len(revisions) == 1 else None
                return {**build_record(job, build), "commit": commit}
        raise RuntimeError(f"已检查 Jenkins 最近 {len(builds)} 次构建，未找到匹配 {project}@{branch} 的 Git checkout。")


def main(argv=None, *, prog=None):
    parser = argparse.ArgumentParser(prog=prog, description="读取 Jenkins Job 的构建记录")
    parser.add_argument("--job-url", required=True, help="Jenkins Job HTTPS 链接")
    parser.add_argument("--number", type=int, help="选择指定构建号，默认读取最新构建")
    args = parser.parse_args(argv)
    try:
        report = JenkinsClient.from_environment().build(args.job_url, args.number)
    except (RuntimeError, ValueError) as error:
        print(redact(str(error)), file=sys.stderr)
        return 1
    print(redact(json.dumps(report, ensure_ascii=False, indent=2)))
    return 0
