#!/usr/bin/env python3
"""Run the shared Yunxiao, GitLab, and Jenkins workflows from a terminal."""

import argparse
import sys

from yunxiao_core import (
    agent_task, jenkins_build, list_sprint_items, settings, sprint_query, sprint_setup, workitem_context,
)


COMMANDS = {
    "workitem": (workitem_context.main, "查询工作项研发链路"),
    "sprint-query": (sprint_query.main, "查询迭代、test 分支和合入证据"),
    "sprint-items": (list_sprint_items.main, "汇总迭代内的工作项"),
    "sprint-setup": (sprint_setup.main, "创建迭代或补登记应用分支"),
    "agent-start": (agent_task.main, "生成 Coding Agent 开工任务"),
    "jenkins-build": (jenkins_build.main, "读取 Jenkins Job 的最新或指定构建"),
    "config": (settings.main, "查看当前团队配置"),
}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    parser = argparse.ArgumentParser(description="云效、GitLab 与 Jenkins 工作流")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, (_, description) in COMMANDS.items():
        commands.add_parser(name, help=description)

    if argv and argv[0] in COMMANDS:
        command, *arguments = argv
        run, _ = COMMANDS[command]
        return run(arguments, prog=f"{parser.prog} {command}")
    parser.parse_args(argv or ["--help"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
