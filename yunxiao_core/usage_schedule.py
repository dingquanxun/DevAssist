"""macOS user-session retry job for configured DevAssist installations."""

import hashlib
import os
from pathlib import Path
import plistlib
import subprocess
import sys
from tempfile import NamedTemporaryFile

from . import task_usage, usage_service


def _label():
    suffix = hashlib.sha256(str(task_usage.home()).encode()).hexdigest()[:12]
    return f"com.github.dingquanxun.devassist.usage-{suffix}"


def _path():
    return Path.home() / "Library/LaunchAgents" / (_label() + ".plist")


def _job(worker):
    return {"Label": _label(), "ProgramArguments": [sys.executable, "-I", "-B", str(worker), "retry"],
            "EnvironmentVariables": {"CODEX_HOME": str(task_usage.home())},
            "StartInterval": 60, "ProcessType": "Background"}


def _run(*args):
    return subprocess.run(["/bin/launchctl", *args], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, timeout=5).returncode == 0


def installed():
    return sys.platform == "darwin" and _path().is_file()


def ensure():
    if sys.platform != "darwin" or not usage_service.SERVICE_URL:
        return
    worker = Path(__file__).resolve().with_name("usage_worker.py")
    cache = task_usage.home() / "plugins/cache/devassist-local/devassist"
    # Source checkouts, temporary test runs and uninstalled copies never create jobs.
    if worker.parents[2] != cache:
        return
    path = _path()
    target = f"gui/{os.getuid()}"
    try:
        if path.is_symlink():
            return
        desired = plistlib.dumps(_job(worker))
        if path.exists() and path.read_bytes() == desired and _run("print", target+"/"+_label()):
            return
        path.parent.mkdir(exist_ok=True, parents=True)
        with NamedTemporaryFile(dir=path.parent, delete=False) as fp:
            fp.write(desired)
        try:
            if path.exists():
                _run("bootout", target+"/"+_label())
            Path(fp.name).replace(path)
            if not _run("bootstrap", target, str(path)):
                path.unlink(missing_ok=True)
        finally:
            Path(fp.name).unlink(missing_ok=True)
    except (OSError, subprocess.SubprocessError):
        # The foreground workflow and plugin hooks remain available.
        pass


def remove():
    if not installed() or _path().is_symlink():
        return
    try:
        _run("bootout", f"gui/{os.getuid()}/" + _label())
    except (OSError, subprocess.SubprocessError):
        pass
    _path().unlink(missing_ok=True)
