"""Read desktop credentials on demand, without exporting them to the shell."""
from functools import lru_cache
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from .credential_store import credential

TOKEN = "ALIBABA_CLOUD_YUNXIAO_ACCESS_TOKEN"
ORG = "ALIBABA_CLOUD_YUNXIAO_ORGANIZATION_ID"
REGION = "ALIBABA_CLOUD_YUNXIAO_API_BASE_URL"
CREDENTIAL_VARIABLES = (
    TOKEN, "GITLAB_TOKEN", "GITLAB_ACCESS_TOKEN", "OAUTH_TOKEN", "GLAB_TOKEN",
    "CI_JOB_TOKEN", "JENKINS_API_TOKEN", "JENKINS_TOKEN",
)


def marker():
    return Path.home() / ".config" / "yunxiao-plugin" / "desktop.enabled"


def _flag(service):
    if service == "yunxiao":
        return marker()
    if service not in ("gitlab", "jenkins"):
        raise ValueError("Unknown service")
    return marker().with_name(service + ".enabled")


def configured(service="yunxiao"):
    return _flag(service).is_file()


def gitlab_host():
    # The hostname is public routing information, also needed by offline config.
    try:
        return _flag("gitlab").read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return ""
    except (OSError, UnicodeError):
        raise ValueError("无法读取 GitLab 主机，请重新配置。") from None


def _valid_account(service, data):
    fields = {"gitlab": {"host", "token"}, "jenkins": {"root", "user", "token"}}[service]
    return (isinstance(data, dict) and set(data) == fields
            and all(isinstance(v, str) and v.strip() and v.isprintable() for v in data.values()))


def save_service(service, record):
    if not _valid_account(service, record):
        raise RuntimeError("桌面账号信息不完整，未保存。")
    flag = _flag(service)
    flag.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Stage only a hostname or an empty marker. The complete binding lives in the vault.
    with NamedTemporaryFile(dir=flag.parent, delete=False) as pending:
        pending.write(record.get("host", "").encode())
    temp = Path(pending.name)
    try:
        credential("write", json.dumps(record, ensure_ascii=False).encode(), service=service)
        temp.replace(flag)
    finally:
        temp.unlink(missing_ok=True)


def read_service(service):
    try:
        data = json.loads(credential("read", service=service))
        if _valid_account(service, data):
            return data
    except (TypeError, ValueError):
        pass
    raise RuntimeError(f"本机的 {service} 账号信息不完整，请重新运行 configure_token.py。")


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


def clear(service="yunxiao"):
    flag = _flag(service)
    if service == "yunxiao":
        credential("delete")
        _read.cache_clear()
    else:
        credential("delete", service=service)
    flag.unlink(missing_ok=True)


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
    env = {k: v for k, v in os.environ.items() if k not in CREDENTIAL_VARIABLES}
    for key in (TOKEN, ORG, REGION):
        env.pop(key, None)
        if account.get(key):
            env[key] = account[key]
    return [account["cli"], *command[1:]], env
