import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from subprocess import TimeoutExpired

from .cli_io import redact, safe_json
from .desktop_auth import configured
from .integrity import compare_builds, inspect_build

PROG = "yunxiao-plugin"
DEFAULT_COMMANDS = ("git", "glab", "aliyun")
_TIMEOUT = 10.0
_VERSION = re.compile(r"aliyun-cli-devops\s+(\d+\.\d+\.\d+)\b")


def load_config():
    from .settings import settings
    return settings()


def _aliyun_version(path):
    try:
        proc = subprocess.run([path, "devops", "version"], capture_output=True,
                              text=True, timeout=_TIMEOUT)
    except (RuntimeError, OSError, ValueError, TimeoutExpired):
        return None  # 超时或无法执行:不携带任何输出细节
    found = _VERSION.match(proc.stdout or "") if proc.returncode == 0 else None
    return found.group(1) if found else None


def _dependencies():
    found = {name: shutil.which(name) for name in DEFAULT_COMMANDS}
    deps = {name: {"available": bool(path)} for name, path in found.items()}
    if found["aliyun"]:
        version = _aliyun_version(found["aliyun"])
        deps["aliyun"]["version"] = version
        deps["aliyun"]["devopsAvailable"] = version is not None
    return deps


def _yunxiao(env):
    if configured():
        return "desktop_configured_unverified"
    if not env.get("ALIBABA_CLOUD_YUNXIAO_ACCESS_TOKEN"):
        return "missing_token"
    if not (env.get("ALIBABA_CLOUD_YUNXIAO_ORGANIZATION_ID")
            or env.get("ALIBABA_CLOUD_YUNXIAO_API_BASE_URL")):
        return "missing_config"
    return "configured_unverified"


def _jenkins(env):
    if configured("jenkins"):
        return "desktop_configured_unverified"
    user = env.get("JENKINS_USER") or env.get("JENKINS_USERNAME")
    token = env.get("JENKINS_API_TOKEN") or env.get("JENKINS_TOKEN")
    if not token and (user or env.get("JENKINS_URL")):
        return "missing_token"
    if user and token and env.get("JENKINS_URL"):
        return "configured_unverified"
    return "missing_config"


def _services(env):
    return {
        "yunxiao": {"status": _yunxiao(env)},
        "jenkins": {"status": _jenkins(env)},
        "gitlab": ({"status": "desktop_configured_unverified"} if configured("gitlab") else
                   {"status": "unverified", "reason": "外部凭证无法离线推断"}),
    }


def _config(env):
    source = ("env" if env.get("YUNXIAO_CONFIG_PATH")
              else "user" if (Path.home() / ".config" / PROG / "config.json").is_file()
              else "builtin")
    try:
        load_config()
        state = "ok"
    except (RuntimeError, OSError, ValueError, TimeoutExpired):
        state = "invalid"  # 不泄露错误文本
    return {"source": source, "state": state}


def main(argv=None, *, prog=None, commands=None):
    parser = argparse.ArgumentParser(prog=prog or PROG, description="离线本地诊断")
    parser.add_argument("--compare", metavar="PATH", help="与另一目录的构建比对")
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parent.parent  # 默认 root:本模块父目录的父目录
    problems = []
    report = {
        "python": sys.executable,
        "entry": str(Path(sys.argv[0]).resolve()),
        "root": str(root),
        "commands": sorted(commands or ()),
        "dependencies": _dependencies(),
        "services": _services(os.environ),
        "config": _config(os.environ),
    }
    try:
        build = inspect_build(root)
    except (RuntimeError, OSError, ValueError, TimeoutExpired):
        build = None
    build = build if isinstance(build, dict) and build else {"status": "unverified"}
    report["build"] = build
    if commands is None:
        report["commands"] = build.get("commands", [])
    if build.get("status") == "unverified":
        problems.append("build_unverified")
    if build.get("status") == "modified":
        problems.append("build_modified")
    if report["config"]["state"] == "invalid":
        problems.append("config_invalid")
    if args.compare:
        try:
            result = compare_builds(root, Path(args.compare))
        except (RuntimeError, OSError, ValueError, TimeoutExpired):
            result = {"matches": False, "note": "比较失败"}
        report["compare"] = result if isinstance(result, dict) else {"matches": False}
        if not report["compare"].get("matches"):
            problems.append("compare_mismatch")
    report["ok"] = not problems
    if problems:
        report["problems"] = problems
    print(safe_json(report, redact))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
