"""Read team defaults from configuration outside the plugin bundle."""

import argparse
from dataclasses import dataclass
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import sys
from typing import Optional


DEFAULT_GITLAB_HOST = "gitlab.com"
HOSTNAME = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)*[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\Z")


@dataclass(frozen=True)
class Settings:
    gitlab_host: str
    business_project: Optional[str] = None
    development_project: Optional[str] = None


@lru_cache(maxsize=1)
def settings():
    configured_path = os.environ.get("YUNXIAO_CONFIG_PATH")
    path = (Path(configured_path).expanduser() if configured_path
            else Path.home() / ".config" / "yunxiao-plugin" / "config.json")
    try:
        values = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        if configured_path:
            raise ValueError(f"找不到 DevAssist 配置文件 {path}。") from error
        values = {}
    except (OSError, ValueError) as error:
        raise ValueError(f"无法读取 DevAssist 的 JSON 配置 {path}。") from error

    if not isinstance(values, dict):
        raise ValueError("DevAssist 配置应为 JSON 对象。")
    host = values.get("gitlabHost", DEFAULT_GITLAB_HOST)
    if not isinstance(host, str) or not HOSTNAME.fullmatch(host.strip().lower()):
        raise ValueError("gitlabHost 应为 GitLab 主机名，例如 gitlab.example.com。")

    projects = []
    for key in ("businessProject", "developmentProject"):
        value = values.get(key)
        if value is not None and (not isinstance(value, str) or not value.strip() or len(value.splitlines()) != 1):
            raise ValueError(f"{key} 应为单行的云效项目名称。")
        projects.append(value.strip() if value else None)
    return Settings(host.strip().lower(), *projects)


def main(argv=None, *, prog=None):
    parser = argparse.ArgumentParser(prog=prog, description="查看当前团队配置")
    parser.parse_args(argv)
    try:
        current = settings()
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    print(json.dumps({"gitlabHost": current.gitlab_host, "businessProject": current.business_project,
                      "developmentProject": current.development_project}, ensure_ascii=False, indent=2))
    return 0
