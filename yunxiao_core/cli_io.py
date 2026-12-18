"""Read JSON from local CLI tools and protect credentials in output."""

from collections.abc import Callable
import json
import os
import subprocess
from typing import Any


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
    try:
        result = subprocess.run(
            command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout,
        )
    except OSError as error:
        raise RuntimeError(f"{context}: could not run {command[0]}: {error.strerror}") from error
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(f"{context}: {command[0]} timed out") from error

    if result.returncode:
        detail = redact((result.stderr or result.stdout).strip())[:500]
        raise RuntimeError(f"{context}: {command[0]} exited {result.returncode}: {detail}")
    if allow_empty and not result.stdout.strip():
        return None
    try:
        return json.loads(result.stdout)
    except ValueError as error:
        raise RuntimeError(f"{context}: expected JSON from {command[0]}") from error


def record_list(payload, context):
    if not isinstance(payload, list) or any(not isinstance(row, dict) for row in payload):
        raise RuntimeError(f"{context}: expected a list of records")
    return payload
