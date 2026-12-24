#!/usr/bin/env python3
"""Configure personal DevAssist accounts in the current user's OS credential store."""
import getpass
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import warnings

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(ROOT if (ROOT / "yunxiao_core").is_dir() else ROOT / "plugins" / "devassist"))
    sys.path.insert(0, str(ROOT / "scripts"))
    from start_codex import connect
else:
    from .start_codex import connect
from yunxiao_core import desktop_auth as auth, gitlab_api
from yunxiao_core.cli_io import CREDENTIAL_VARIABLES
from yunxiao_core.jenkins_build import JenkinsClient, https_url
from yunxiao_core.settings import HOSTNAME, settings


SERVICES = {"yunxiao": "云效", "gitlab": "GitLab", "jenkins": "Jenkins"}
USAGE = ("用法  python3 scripts/configure_token.py [--service yunxiao|gitlab|jenkins|usage] [--clear]\n"
         "不带参数可选多项。--status 仅显示本机保存状态。单用 --clear 只删除云效账号。")


def secret(prompt):
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        token = getpass.getpass(prompt + "（隐藏输入） ").strip()
    if not token or not token.isascii() or not token.isprintable() or any(c.isspace() for c in token):
        raise RuntimeError("未输入有效的 Token，未保存。")
    return token


def configure_yunxiao():
    exe = shutil.which("aliyun")
    if not exe or not Path(exe).is_absolute():
        raise RuntimeError("未找到可用的阿里云 CLI，请先运行安装脚本。")
    env = {key: value for key, value in os.environ.items() if key not in CREDENTIAL_VARIABLES}
    connect(env, executable=exe)
    auth.save(env, exe)


def configure_gitlab():
    current = settings()
    default = current.gitlab_host if current.explicit_gitlab_host or auth.configured("gitlab") else ""
    prompt = f"GitLab 域名（回车使用 {default}） " if default else "GitLab 域名（例如 gitlab.example.com） "
    host = (input(prompt).strip().lower() or default).removeprefix("https://").rstrip("/")
    if not HOSTNAME.fullmatch(host):
        raise RuntimeError("请填写 GitLab 主机名，不含仓库路径。")
    if current.explicit_gitlab_host and host != current.gitlab_host:
        raise RuntimeError("与团队配置的 gitlabHost 不一致，请先核对配置。")
    print(f"请确认实例为 https://{host}。查询只需 read_api。通过 API 创建生产分支 MR 时，传统令牌需 api 权限。")
    print("提交和推送代码沿用本机 Git 的 SSH 或 HTTPS 认证。这里仅验证 GitLab 身份，不测试写入。")
    token = secret("GitLab 个人访问令牌")
    me = gitlab_api.read(host, token, "user")
    if not isinstance(me, dict) or type(me.get("id")) is not int or me["id"] <= 0:
        raise RuntimeError("未能核实 GitLab 身份，请检查个人令牌和读取权限。")
    auth.save_service("gitlab", {"host": host, "token": token})
    settings.cache_clear()


def configure_jenkins():
    root = input("Jenkins HTTPS 根地址（保留实例路径前缀，不含 Job 路径） ").strip().rstrip("/")
    parts = https_url(root, "Jenkins 根地址")
    if any(part in ("job", "view", ".", "..") for part in parts.path.split("/")):
        raise RuntimeError("请填写 Jenkins 根地址，不要粘贴 Job 链接。")
    user = input("Jenkins 用户 ID ").strip()
    if not user or not user.isprintable() or ":" in user:
        raise RuntimeError("请填写有效的 Jenkins 用户 ID。")
    print(f"请确认 Jenkins 实例为 {root}。")
    token = secret("Jenkins 个人 API Token")
    JenkinsClient(root, user, token).verify_identity()
    auth.save_service("jenkins", {"root": root, "user": user, "token": token})


def configure_usage(clear):
    from yunxiao_core import usage_upload
    if clear:
        usage_upload.disable()
        print("已关闭团队上传，清除本机上传凭据和待传列表。保留本机统计和已上传的数据。")
        return
    endpoint = input("团队用量服务 HTTPS 根地址 ").strip().rstrip("/")
    print(f"请核对接收地址 {endpoint}。不要使用云效、GitLab 或 Jenkins 的令牌。")
    token = secret("团队用量专用令牌")
    account = usage_upload.verify(endpoint, token)
    print(f"接收地址 {endpoint}，范围 {account['scope']}，成员 {account['member']}。")
    print("启用后自动上传该范围的新轮次，包括云效用户 ID、组织名称、设备 ID、工作项 ID、编号和标题，"
          "以及用量去重标识、父轮次标识、开始时间、用时、Token、Agent、模型和状态。对话正文、代码和业务凭据不会上传。")
    print("若更换地址、组织或成员，将清空原待传列表。本机明细保留。")
    if input("确认开启请输入“上传”，其他输入取消 ").strip() != "上传":
        print("已取消，原设置不变。")
        return
    usage_upload.enable(account, token)
    print("团队用量上传已开启。可信事件脚本会自动发送，也可在 Codex 里要求补传。")


def status():
    for i, (service, name) in enumerate(SERVICES.items(), 1):
        print(f"{i}. {name}　" + ("已保存" if auth.configured(service) else "未配置"))


def select_services():
    status()
    answer = input("输入序号，多项用空格分隔。回车只配置未保存的服务，输入 q 退出 ").strip()
    if answer.lower() == "q":
        return []
    if not answer:
        return [name for name in SERVICES if not auth.configured(name)]
    numbers = dict(enumerate(SERVICES, 1))
    choices = answer.replace(",", " ").replace("，", " ").split()
    if not choices or any(c not in ("1", "2", "3") for c in choices):
        raise RuntimeError("请用 1、2、3 选择服务。")
    return list(dict.fromkeys(numbers[int(c)] for c in choices))


def main():
    args = sys.argv[1:]
    if args in (["--help"], ["-h"]):
        print(USAGE)
        return
    if args == ["--status"]:
        status()
        print("以上为本机保存状态，未联网检查权限。")
        return
    clear = "--clear" in args
    if clear:
        args.remove("--clear")
    if (not sys.stdin.isatty() or
            (args and (len(args) != 2 or args[0] != "--service" or args[1] not in (*SERVICES, "usage")))):
        sys.exit("请在个人终端运行 configure_token.py，不接受 Token 参数或管道输入。\n" + USAGE)
    try:
        # Optional, never included when the regular setup wizard selects all accounts.
        if args == ["--service", "usage"]:
            return configure_usage(clear)
        if clear:
            service = args[1] if args else "yunxiao"
            auth.clear(service)
            settings.cache_clear()
            print(f"已删除本机保存的{SERVICES[service]}账号。服务端的令牌仍需自行撤销。")
            return
        print("请暂停屏幕共享。各账号单独验证并存入本机系统凭据库，未选中的账号保持原样。")
        selected = [args[1]] if args else select_services()
        failed = []
        for service in selected:
            name = SERVICES[service]
            try:
                {"yunxiao": configure_yunxiao, "gitlab": configure_gitlab,
                 "jenkins": configure_jenkins}[service]()
                print(f"{name}账号已保存。")
            except (RuntimeError, ValueError, OSError) as error:
                reason = str(error) if isinstance(error, RuntimeError) else "请核对实例地址、账号和本机文件权限。"
                print(f"{name} 配置未完成。{reason}", file=sys.stderr)
                failed.append(service)
        if failed:
            sys.exit("可用 --service 单独重试 " + "、".join(failed))
        if selected:
            print("可以关闭终端，直接打开 Codex 桌面端，在项目里新开对话。")
    except RuntimeError as error:
        sys.exit(str(error))
    except sqlite3.Error:
        sys.exit("请检查本机用量库的文件权限和占用情况，再核对用量上传状态。")
    except (OSError, KeyboardInterrupt, EOFError, getpass.GetPassWarning):
        sys.exit("已停止。已完成的配置保留，请确认终端支持隐藏输入后重试。")


if __name__ == "__main__":
    main()
