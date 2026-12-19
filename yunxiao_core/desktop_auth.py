"""Use the desktop account only for Yunxiao subprocesses, never the parent environment."""
from functools import lru_cache
import json
import os
from pathlib import Path

from .credential_store import credential

TOKEN = "ALIBABA_CLOUD_YUNXIAO_ACCESS_TOKEN"
ORG = "ALIBABA_CLOUD_YUNXIAO_ORGANIZATION_ID"
REGION = "ALIBABA_CLOUD_YUNXIAO_API_BASE_URL"


def marker():
    return Path.home() / ".config" / "yunxiao-plugin" / "desktop.enabled"


def configured():
    return marker().is_file()


def save(env, executable):
    # Keep the endpoint, organization and executable bound to the same secret.
    record = {key: env[key] for key in (TOKEN, REGION, ORG) if env.get(key)}
    if (not record.get(TOKEN) or bool(record.get(ORG)) == bool(record.get(REGION))
            or not Path(executable).is_absolute()):
        raise RuntimeError("请检查云效账号及阿里云 CLI 的安装路径。")
    record["cli"] = str(executable)
    payload = json.dumps(record).encode()
    flag = marker()
    flag.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    credential("write", payload)
    _read.cache_clear()
    flag.touch(mode=0o600, exist_ok=True)


def clear():
    credential("delete")
    _read.cache_clear()
    marker().unlink(missing_ok=True)


@lru_cache(maxsize=1)
def _read():
    try:
        record = json.loads(credential("read"))
        if (isinstance(record, dict) and isinstance(record.get(TOKEN), str) and record[TOKEN]
                and isinstance(record.get("cli"), str) and Path(record["cli"]).is_absolute()
                and bool(record.get(ORG)) != bool(record.get(REGION))):
            return record
    except (TypeError, ValueError):
        pass
    raise RuntimeError("桌面账号配置不完整，请在个人终端重新运行 configure_token.py。")


def setting(key):
    if key not in (ORG, REGION):
        raise ValueError("Unsupported setting")
    return (_read() if configured() else os.environ).get(key, "")


def invocation(command):
    if command[:2] != ["aliyun", "devops"] or not configured():
        return command, None
    account = _read()
    # Never mix an inherited endpoint/account with a stored token. Only pass
    # the secret to the CLI selected during the interactive setup.
    args = command[3:]
    for i, arg in enumerate(args):
        flag, _, value = arg.partition("=")
        if flag in ("--endpoint", "--api-base-url", "--yunxiao-access-token",
                    "--cli-dry-run", "--log-level"):
            raise RuntimeError("桌面凭据不支持覆盖接入地址、Token 或调试输出。")
        if flag == "--organization-id":
            org = value if "=" in arg else (args[i + 1] if i + 1 < len(args) else "")
            if not org or org != account.get(ORG):
                raise RuntimeError("请求的组织与本机云效账号不一致，请核对工作项链接或重新配置。")
    env = os.environ.copy()
    for key in (TOKEN, ORG, REGION):
        env.pop(key, None)
        if account.get(key):
            env[key] = account[key]
    return [account["cli"], *command[1:]], env
