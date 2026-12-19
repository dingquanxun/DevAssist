"""Read JSON from local CLI tools and protect credentials in output."""

from collections.abc import Callable
import json
import os
import subprocess
import sys
from typing import Any

from . import desktop_auth


CREDENTIAL_VARIABLES = (
    "ALIBABA_CLOUD_YUNXIAO_ACCESS_TOKEN", "GITLAB_TOKEN", "GITLAB_ACCESS_TOKEN",
    "OAUTH_TOKEN", "GLAB_TOKEN", "CI_JOB_TOKEN", "JENKINS_API_TOKEN", "JENKINS_TOKEN",
)


def redact(text):
    for key in CREDENTIAL_VARIABLES:
        token = os.environ.get(key)
        if token:
            text = text.replace(token, "[redacted]")
    return text


def _walk(value: Any, redact: Callable[[str], str]) -> Any:
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {k: _walk(v, redact) for k, v in value.items()}
    if isinstance(value, list):
        return [_walk(item, redact) for item in value]
    if isinstance(value, tuple):
        return tuple(_walk(item, redact) for item in value)
    return value


def safe_json(payload: Any, redact: Callable[[str], str]) -> str:
    return json.dumps(_walk(payload, redact), ensure_ascii=False, indent=2)


def cli_json(command, context, timeout=45, *, allow_empty=False):
    args, env = desktop_auth.invocation(command)
    try:
        result = subprocess.run(
            args, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout,
        )
    except OSError as error:
        raise RuntimeError(f"{context}: could not run {command[0]}: {error.strerror}") from error
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(f"{context}: {command[0]} timed out") from error

    if env is not None:
        token = env[desktop_auth.TOKEN]
        result.stdout = (result.stdout or "").replace(token, "[redacted]")
        result.stderr = (result.stderr or "").replace(token, "[redacted]")
    if result.returncode:
        detail = redact((result.stderr or result.stdout).strip())[:500]
        raise RuntimeError(f"{context}: {command[0]} exited {result.returncode}: {detail}")
    if allow_empty and not result.stdout.strip():
        return None
    try:
        data = json.loads(result.stdout)
        if env is not None:
            return _walk(data, lambda text: text.replace(token, "[redacted]"))
        return data
    except ValueError as error:
        raise RuntimeError(f"{context}: expected JSON from {command[0]}") from error


def record_list(payload, context):
    if not isinstance(payload, list) or any(not isinstance(row, dict) for row in payload):
        raise RuntimeError(f"{context}: expected a list of records")
    return payload


def devops_main(argv, *, prog=None):
    """Run skill operations that have no higher-level workflow command."""
    if not argv or not argv[0].startswith(("projex-", "base-", "flow-")):
        print("用法  yunxiao_cli.py devops <projex-… | base-… | flow-…> [参数]", file=sys.stderr)
        return 1
    try:
        result = cli_json(["aliyun", "devops", *argv], "云效操作", allow_empty=True)
    except RuntimeError as error:
        print(redact(str(error)), file=sys.stderr)
        return 1
    if result is not None:
        print(safe_json(result, redact))
    return 0
