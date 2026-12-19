#!/usr/bin/env python3
"""Optional interactive launcher. Run privately from the application repository."""
import getpass
import json
import os
import re
import subprocess
import sys
from urllib.parse import urlsplit
import warnings

TOKEN = "ALIBABA_CLOUD_YUNXIAO_ACCESS_TOKEN"
ORG = "ALIBABA_CLOUD_YUNXIAO_ORGANIZATION_ID"
REGION = "ALIBABA_CLOUD_YUNXIAO_API_BASE_URL"


def query(operation, env, executable="aliyun"):
    try:
        result = subprocess.run(
            [executable, "devops", operation], env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=45,
        )
        return json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        raise RuntimeError(f"{operation} 失败。请核对网络、Token 有效期和读取权限。") from None


def select_org(orgs):
    if not isinstance(orgs, list) or not orgs or not all(
        isinstance(row, dict) and isinstance(row.get("id"), str)
        and re.fullmatch(r"[A-Za-z0-9_-]+", row["id"]) for row in orgs
    ):
        raise RuntimeError("没有可用的组织。请核对组织列表读取权限，或复用本机的组织 ID。")
    if len(orgs) == 1:
        return orgs[0]["id"]
    for number, row in enumerate(orgs, 1):
        name = "".join(c for c in str(row.get("name", "")) if c.isprintable())
        print(f"{number}. {name} ({row['id']})")
    choice = input("请选择本次使用的组织序号 ").strip()
    if choice not in {str(i) for i in range(1, len(orgs) + 1)}:
        raise RuntimeError("未选择有效组织，已取消。")
    return orgs[int(choice) - 1]["id"]


def connect(env, *, executable="aliyun"):
    if env.get(REGION, "").rstrip("/") == "https://openapi-rdc.aliyuncs.com":
        env.pop(REGION)
    if env.get(REGION):
        address = env[REGION]
        url = urlsplit(address)
        if (not url.hostname or url.scheme != "https" or url.username is not None
                or url.query or url.fragment or any(not c.isprintable() for c in address)):
            raise RuntimeError("请核对云效实例的 HTTPS 接入地址。")
        print("将连接云效实例", address)
        if input("与本人云效控制台的接入地址一致时，输入 YES 继续 ") != "YES":
            raise RuntimeError("已取消，尚未发送请求。")
        env.pop(ORG, None)
    if not env.get(TOKEN):
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            env[TOKEN] = getpass.getpass("请粘贴云效个人 Token（隐藏输入） ").strip()
        if not env[TOKEN]:
            raise RuntimeError("未输入 Token，已取消。")
    if not env.get(REGION) and not env.get(ORG):
        env[ORG] = select_org(query("base-list-organizations", env, executable))
    identity = query("base-get-user-by-token", env, executable)
    if not isinstance(identity, dict) or not identity.get("id"):
        raise RuntimeError("无法核实云效账号，请检查本人信息读取权限。")


def main():
    if len(sys.argv) != 1 or not sys.stdin.isatty():
        sys.exit("请自己在项目终端运行，不接收命令行参数或管道输入。")
    env = os.environ.copy()
    try:
        connect(env)
        print("云效身份验证通过。正在当前目录启动 Codex。", flush=True)
        os.execvpe("codex", ["codex"], env)
    except RuntimeError as error:
        sys.exit(str(error))
    except (ValueError, OSError, KeyboardInterrupt, EOFError, getpass.GetPassWarning):
        sys.exit("未能启动。请检查终端是否支持隐藏输入、云效地址及 Codex CLI。")


if __name__ == "__main__":
    main()
