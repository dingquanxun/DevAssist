from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

from .cli_io import redact, safe_json

_SHA_RE = re.compile(r"^[0-9a-fA-F]{4,64}$")
_VALID_DEPLOYMENTS = frozenset({"success", "failed", "unknown"})
_REQUIRED_KEYS = frozenset(
    {"environment", "number", "commit", "result", "deployment", "verified", "url"}
)
_OPTIONAL_KEYS = frozenset({"verificationUrl"})
_ALLOWED_KEYS = _REQUIRED_KEYS | _OPTIONAL_KEYS
_GIT_TIMEOUT_SECONDS = 10.0


def _validate_sha(value: Any, label: str = "SHA") -> str:
    if not isinstance(value, str) or not _SHA_RE.fullmatch(value):
        raise ValueError(f"无效的 {label}: 必须为 4 到 64 位十六进制提交哈希")
    return value


def _validate_repo(repo: Path | str) -> Path:
    path = Path(repo)
    if not path.exists() or not path.is_dir():
        raise ValueError(f"本地 Git 仓库路径不存在或不是目录: {path}")
    return path


def _git_env() -> dict[str, str]:
    env = os.environ.copy()
    env["GIT_NO_LAZY_FETCH"] = "1"
    env["GIT_NO_REPLACE_OBJECTS"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def _run_git(
    repo: Path, args: Sequence[str], *, timeout: float = _GIT_TIMEOUT_SECONDS
) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            env=_git_env(),
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def _resolve_commit(repo: Path, sha: str) -> str | None:
    proc = _run_git(repo, ["rev-parse", "--verify", f"{sha}^{{commit}}"])
    if proc is None or proc.returncode != 0:
        return None
    resolved = proc.stdout.strip()
    if not _SHA_RE.fullmatch(resolved):
        return None
    return resolved


def _is_shallow(repo: Path) -> bool | None:
    proc = _run_git(repo, ["rev-parse", "--is-shallow-repository"])
    if proc is None or proc.returncode != 0:
        return None
    out = proc.stdout.strip().lower()
    if out == "true":
        return True
    if out == "false":
        return False
    return None


def contains(repo: Path | str, fix: str, tip: str) -> bool | None:
    repo_path = _validate_repo(repo)
    fix_sha = _validate_sha(fix, "fix")
    tip_sha = _validate_sha(tip, "tip")

    resolved_fix = _resolve_commit(repo_path, fix_sha)
    resolved_tip = _resolve_commit(repo_path, tip_sha)
    if resolved_fix is None or resolved_tip is None:
        return None

    proc = _run_git(repo_path, ["merge-base", "--is-ancestor", resolved_fix, resolved_tip])
    if proc is None:
        return None
    if proc.returncode == 0:
        return True
    if proc.returncode == 1:
        shallow = _is_shallow(repo_path)
        if shallow is not False:
            return None
        return False
    return None


def _require_non_empty_str(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"字段 {field} 必须为非空字符串")
    return value.strip()


def _validate_build_record(item: Any, index: int) -> dict[str, Any]:
    if not isinstance(item, Mapping):
        raise ValueError(f"第 {index} 条构建记录必须为对象")

    item = {"deployment": "unknown", "verified": False, **item}
    keys = set(item.keys())
    extra = keys - _ALLOWED_KEYS
    if extra:
        raise ValueError(f"第 {index} 条构建记录包含未允许的字段: {', '.join(sorted(extra))}")
    missing = _REQUIRED_KEYS - keys
    if missing:
        raise ValueError(f"第 {index} 条构建记录缺少必填字段: {', '.join(sorted(missing))}")

    environment = _require_non_empty_str(item["environment"], "environment")
    number = item["number"]
    if isinstance(number, bool) or not isinstance(number, int) or number <= 0:
        raise ValueError(f"第 {index} 条构建记录的 number 必须为正整数")

    commit = _validate_sha(item["commit"], "commit")
    result = _require_non_empty_str(item["result"], "result")
    deployment = item["deployment"]
    if not isinstance(deployment, str) or deployment not in _VALID_DEPLOYMENTS:
        raise ValueError(
            f"第 {index} 条构建记录的 deployment 必须为 success、failed 或 unknown"
        )

    verified = item["verified"]
    if not isinstance(verified, bool):
        raise ValueError(f"第 {index} 条构建记录的 verified 必须为布尔值")

    if verified and deployment != "success":
        raise ValueError(f"第 {index} 条构建记录的验收与部署状态冲突")
    url = _require_non_empty_str(item["url"], "url")

    record: dict[str, Any] = {
        "environment": environment,
        "number": number,
        "commit": commit,
        "result": result,
        "deployment": deployment,
        "verified": verified,
        "url": url,
    }
    if "verificationUrl" in item and item["verificationUrl"] is not None:
        record["verificationUrl"] = _require_non_empty_str(
            item["verificationUrl"], "verificationUrl"
        )
    return record


def _environment_status(
    latest_attempt: dict[str, Any],
    latest_success: dict[str, Any] | None,
) -> str:
    if latest_attempt["deployment"] == "unknown":
        return "unknown"
    if latest_success is None:
        return "unknown"
    if not latest_success["verified"]:
        return "unknown"
    contains_fix = latest_success["containsFix"]
    if contains_fix is True:
        return "released"
    if contains_fix is False:
        return "not_released"
    return "unknown"


def report(
    repo: Path | str, fix: str, builds: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    repo_path = _validate_repo(repo)
    fix_sha = _validate_sha(fix, "fix")

    if not isinstance(builds, list):
        raise ValueError("builds 必须为 JSON 列表")

    seen: set[tuple[str, int]] = set()
    by_env: dict[str, list[dict[str, Any]]] = {}
    ancestry_cache: dict[str, bool | None] = {}

    for idx, raw in enumerate(builds):
        record = _validate_build_record(raw, idx)
        key = (record["environment"], record["number"])
        if key in seen:
            raise ValueError(
                f"检测到重复的环境与构建号: environment={key[0]}, number={key[1]}"
            )
        seen.add(key)

        commit = record["commit"]
        if commit not in ancestry_cache:
            ancestry_cache[commit] = contains(repo_path, fix_sha, commit)
        record["containsFix"] = ancestry_cache[commit]
        by_env.setdefault(record["environment"], []).append(record)

    environments: dict[str, dict[str, Any]] = {}
    for env_name in sorted(by_env):
        env_records = sorted(by_env[env_name], key=lambda r: r["number"])
        latest_attempt = env_records[-1]
        successful = [r for r in env_records if r["deployment"] == "success"]
        latest_success = successful[-1] if successful else None
        verified_list = [r for r in successful if r["verified"] is True]
        latest_verified = verified_list[-1] if verified_list else None

        environments[env_name] = {
            "status": _environment_status(latest_attempt, latest_success),
            "latestAttempt": latest_attempt,
            "latestSuccessfulDeployment": latest_success,
            "latestVerified": latest_verified,
            "records": env_records,
        }

    return {"fix": fix_sha, "environments": environments}


def _build_parser(prog: str | None = None) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog,
        description="核对本地 Git 仓库中的修复提交是否包含在构建与部署记录中",
    )
    parser.add_argument("--checkout", required=True, help="本地 Git 仓库路径")
    parser.add_argument("--fix", required=True, help="修复提交的十六进制 SHA")
    parser.add_argument("--evidence", help="构建与部署证据 JSON 文件路径")
    parser.add_argument(
        "--build",
        action="append",
        nargs=2,
        metavar=("ENV", "SHA"),
        help="仅做祖先检查的环境与提交 SHA，可重复指定",
    )
    return parser


def main(argv: Sequence[str] | None = None, *, prog: str | None = None) -> int:
    parser = _build_parser(prog=prog)
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2

    if not args.evidence and not args.build:
        print("错误: 必须至少提供 --evidence 或 --build 参数之一", file=sys.stderr)
        return 2

    try:
        repo_path = _validate_repo(args.checkout)
        fix_sha = _validate_sha(args.fix, "fix")

        if args.evidence:
            evidence_path = Path(args.evidence)
            if not evidence_path.is_file():
                raise ValueError(f"证据文件不存在: {evidence_path}")
            try:
                raw_data = json.loads(evidence_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                raise ValueError(f"证据文件不是有效的 JSON: {exc}") from exc
            output: dict[str, Any] = report(repo_path, fix_sha, raw_data)
        else:
            output = {"fix": fix_sha, "environments": {}}

        if args.build:
            checks: dict[str, list[dict[str, Any]]] = {}
            for env_raw, sha_raw in args.build:
                env_name = _require_non_empty_str(env_raw, "environment")
                tip_sha = _validate_sha(sha_raw, "build SHA")
                checks.setdefault(env_name, []).append(
                    {"commit": tip_sha, "containsFix": contains(repo_path, fix_sha, tip_sha)}
                )
            if args.evidence:
                output["buildChecks"] = checks
            else:
                output = {"fix": fix_sha, "environments": checks}

        print(safe_json(output, redact))
        return 0
    except (OSError, ValueError) as exc:
        print(redact(f"错误　{exc}"), file=sys.stderr)
        return 1
