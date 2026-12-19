#!/usr/bin/env python3
"""Configure the Codex desktop plugin once, privately, in a personal terminal."""
import getpass
import os
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT if (ROOT / "yunxiao_core").is_dir() else ROOT / "plugins" / "devassist"))
    sys.path.insert(0, str(ROOT / "scripts"))
    from start_codex import connect
else:
    from .start_codex import connect
from yunxiao_core import desktop_auth as auth


def main():
    if sys.argv[1:] not in ([], ["--clear"]) or not sys.stdin.isatty():
        sys.exit("请在个人终端运行 configure_token.py，不接受 Token 参数或管道输入。")
    try:
        if sys.argv[1:]:
            auth.clear()
            print("已删除本机保存的云效账号。")
            return
        exe = shutil.which("aliyun")
        if not exe or not Path(exe).is_absolute():
            sys.exit("未找到可用的阿里云 CLI，请先运行安装脚本。")
        env = os.environ.copy()
        env.pop(auth.TOKEN, None)
        print("本次将向云效验证身份，验证通过后把账号存入本机系统凭据库。")
        connect(env, executable=exe)
        auth.save(env, exe)
        print("云效账号已保存。直接打开 Codex 桌面端，在项目里新建对话即可。")
    except RuntimeError as error:
        sys.exit(str(error))
    except (ValueError, OSError, KeyboardInterrupt, EOFError, getpass.GetPassWarning):
        sys.exit("配置未完成。请检查终端是否支持隐藏输入、云效实例地址及用户目录权限。")


if __name__ == "__main__":
    main()
