#!/usr/bin/env python3
"""Read one Jenkins build using a personal macOS login Keychain entry."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

if __name__ == "__main__":
    here = Path(__file__).resolve().parent
    bundle = here / "plugins" / "devassist"
    sys.path.insert(0, str(bundle if bundle.is_dir() else here.parents[1]))

from yunxiao_core.jenkins_build import JenkinsClient


def latest(root, user, job):
    if sys.platform != "darwin":
        raise RuntimeError("此示例仅适用于 macOS。其他系统请用练习包中的环境变量方式。")
    root = root.strip().rstrip("/")
    user = user.strip()
    if not user or ":" in user:
        raise ValueError("请填写 Jenkins 用户 ID。")
    # Validate the instance and its Job before requesting access to the Keychain.
    page = JenkinsClient(root, user, "").job_url(job)
    try:
        result = subprocess.run(
            ["/usr/bin/security", "find-generic-password", "-s", "DevAssist Jenkins " + root,
             "-a", user, "-w"],
            stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=60,
        )
        token = result.stdout.decode("utf-8").rstrip("\r\n")
    except (OSError, UnicodeError, subprocess.SubprocessError):
        raise RuntimeError("无法读取钥匙串，请核对项目名称、用户 ID 和系统授权。") from None
    if not token:
        raise RuntimeError("钥匙串中的 Jenkins API Token 为空。")
    record = JenkinsClient(root, user, token).build(page)
    status = "BUILDING" if record.get("building") else record.get("result")
    if status not in ("BUILDING", "SUCCESS", "FAILURE", "UNSTABLE", "ABORTED", "NOT_BUILT"):
        status = "UNKNOWN"
    return {"number": record["number"], "result": status, "url": record["url"]}


def main(argv=None):
    parser = argparse.ArgumentParser(description="用 macOS 钥匙串查询一个 Jenkins Job 的最新构建。")
    parser.add_argument("root", help="Jenkins HTTPS 根地址，包含实例路径前缀")
    parser.add_argument("user", help="Jenkins 用户 ID")
    parser.add_argument("job", help="同一实例的 Job 页面链接")
    args = parser.parse_args(argv)
    try:
        print(json.dumps(latest(args.root, args.user, args.job), ensure_ascii=False))
    except (RuntimeError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
