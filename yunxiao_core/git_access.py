"""Check the business checkout, without importing a key or using a GitLab API token."""

import argparse
import os
from pathlib import Path
import re
import subprocess
from urllib.parse import urlsplit

from .cli_io import CREDENTIAL_VARIABLES, redact, safe_json
from .gitlab_context import run_git
from .settings import HOSTNAME, settings
from . import desktop_auth


SSH_GUIDE = ("有 SSH Key 时先检查 ssh-agent 和 GitLab 账户中的公钥。确认没有可用密钥时，在个人终端运行 "
             'ssh-keygen -t ed25519 -C "工作邮箱"，设置口令，勿覆盖已有文件。'
             "只将 .pub 公钥添加到 GitLab 个人设置的 SSH Keys，然后重新检查业务仓库。")


def _endpoint(url):
    scp = re.fullmatch(r"(?:[\w.-]+@)?([\w.-]+):[^/:].*", url)
    if scp:
        protocol, host = "ssh", scp.group(1).lower()
    else:
        parts = urlsplit(url)
        protocol, host = parts.scheme, parts.hostname or ""
        if protocol == "https" and parts.password is not None:
            raise ValueError("请先移除仓库地址内嵌的密码或令牌，使用本机 Git 凭据管理器。")
        if protocol not in ("https", "ssh") or parts.query or parts.fragment:
            raise ValueError("请指定使用 SSH 或 HTTPS 的 GitLab 业务仓库。")
    if not HOSTNAME.fullmatch(host):
        raise ValueError("无法确认 GitLab 主机，请核对业务仓库的 origin。")
    return protocol, host


def _guidance(protocol, error):
    error = error.casefold()
    if "host key verification failed" in error or "host identification has changed" in error:
        return "先向管理员核对 GitLab 的 SSH 主机指纹。确认一致后在个人终端用 ssh -T git@域名 连接，再重新检查。"
    if protocol == "ssh" and "publickey" in error:
        return "SSH 公钥认证失败。" + SSH_GUIDE
    if protocol == "https" and any(term in error for term in ("authentication failed", "username", "password")):
        return "请在本机 Git 的 HTTPS 凭据管理器中完成登录，再重新检查。无需另配 SSH Key。"
    return "未确认仓库读取权限，请核对网络、VPN、仓库地址和项目成员权限。"


def _check_host(host):
    config = settings()
    if (config.explicit_gitlab_host or desktop_auth.gitlab_host()) and config.gitlab_host != host:
        raise ValueError("主机与 DevAssist 的 GitLab 配置不一致，请核对项目和 SSH 别名。")


def inspect_ssh(host):
    """For first-time users who have not cloned a business repository yet."""
    report = {"ok": False, "protocol": "ssh", "read": "unverified", "push": "unverified"}
    host = host.strip().lower()
    try:
        if not HOSTNAME.fullmatch(host):
            raise ValueError("只填写 GitLab 主机名，不含协议、账号或路径。")
        _check_host(host)
        command = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
                   "-o", "UpdateHostKeys=no", "-o", "ConnectTimeout=8", "git@" + host]
        env = {key: value for key, value in os.environ.items() if key not in CREDENTIAL_VARIABLES}
        result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                errors="replace", env=env, timeout=12)
        output = result.stdout + "\n" + result.stderr
        if result.returncode in (0, 1) and "Welcome to GitLab," in output:
            report.update(ok=True, message="GitLab 已识别现有 SSH 身份，未验证具体仓库的读取或推送权限。")
        else:
            report["message"] = _guidance("ssh", output)
    except ValueError as error:
        report["message"] = str(error)
    except (OSError, subprocess.TimeoutExpired):
        report["message"] = "无法执行 SSH 或连接超时，请检查 OpenSSH、网络和 VPN。"
    return report


def inspect_checkout(checkout):
    report = {"ok": False, "push": "unverified", "read": "unverified"}
    try:
        path = Path(checkout).expanduser().resolve()

        def git(*args):
            return run_git("-C", str(path), *args, isolated=True)

        report["commitIdentity"] = all(git("var", key).returncode == 0
                                       for key in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"))
        fetch = git("remote", "get-url", "--all", "origin")
        push = git("remote", "get-url", "--push", "--all", "origin")
        urls = fetch.stdout.splitlines()
        if fetch.returncode or len(urls) != 1:
            raise ValueError("请指定已克隆的业务仓库，核对是否只有一个 origin 地址。")
        protocol, host = _endpoint(urls[0])
        _check_host(host)
        report["protocol"] = protocol
        if push.returncode or push.stdout.splitlines() != urls:
            raise ValueError("origin 读取和推送地址不一致或不唯一，请核对后再交付。")
        result = git("-c", "protocol.allow=never", "-c", "protocol.ssh.allow=always",
                     "-c", "protocol.https.allow=always", "ls-remote", "--", "origin", "HEAD")
        if result.returncode:
            report["message"] = _guidance(protocol, result.stderr)
            return report
        report["read"] = "verified"
        report["ok"] = report["commitIdentity"]
        report["message"] = f"已通过 {protocol.upper()} 读取业务仓库，沿用本机 Git。未验证推送权限。"
        if not report["commitIdentity"]:
            report["message"] += " 请先在该仓库配置 Git 的 user.name 和 user.email。"
    except (OSError, subprocess.TimeoutExpired):
        report["message"] = "无法执行 Git 或连接超时，请核对业务仓库目录、Git 和网络。"
    except ValueError as error:
        report["message"] = str(error)
    return report


def add_arguments(parser):
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--checkout", help="用本机 Git 联网只读检查指定的 GitLab 业务仓库目录")
    target.add_argument("--gitlab-host", help="未克隆仓库时，联网检查指定 GitLab 域名的 SSH 登录")
    target.add_argument("--check-ssh", action="store_true", help="使用团队配置或已保存的 GitLab 域名检查 SSH 登录")


def inspect_access(args):
    if args.check_ssh:
        try:
            config = settings()
            if config.explicit_gitlab_host or desktop_auth.gitlab_host():
                return inspect_ssh(config.gitlab_host)
        except (OSError, ValueError):
            pass
        return {"ok": False, "message": "没有可确认的 GitLab 主机，请用 --gitlab-host 指定企业域名。"}
    if args.gitlab_host is not None:
        return inspect_ssh(args.gitlab_host)
    return inspect_checkout(args.checkout or ".")


def main(argv=None, *, prog=None):
    parser = argparse.ArgumentParser(prog=prog, description="只读验证本机 Git 能否访问业务仓库")
    add_arguments(parser)
    report = inspect_access(parser.parse_args(argv))
    print(safe_json(report, redact))
    return 0 if report["ok"] else 1
