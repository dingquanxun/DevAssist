#!/usr/bin/env python3
"""Run the shared Yunxiao, GitLab, and Jenkins workflows from a terminal."""

import argparse
import sys

from yunxiao_core import (
    agent_task, cli_io, commands, doctor, git_access, git_delivery, gitlab_mr, jenkins_build, list_sprint_items, merge_check,
    plugin_update, release, release_mr, settings, sprint_query, sprint_setup, task_usage, workitem_context,
)
from yunxiao_core.troubleshoot import main as troubleshoot_main


COMMANDS = {
    "update": (plugin_update.main, "检查 DevAssist 更新、查看更新内容或升级到已确认的版本"),
    "devops": (cli_io.devops_main, "使用本机凭据执行云效 CLI 操作"),
    "workitem": (workitem_context.main, "查询工作项研发链路"),
    "sprint-query": (sprint_query.main, "查询迭代、test 分支和合入证据"),
    "sprint-items": (list_sprint_items.main, "汇总迭代内的工作项"),
    "sprint-setup": (sprint_setup.main, "创建迭代或补登记应用分支"),
    "agent-start": (agent_task.main, "生成 Coding Agent 开工任务"),
    "task-usage": (task_usage.main, "按云效账号和工作项查看本机耗时、各 Agent 和模型的 Token 用量"),
    "merge-check": (merge_check.main, "预检功能分支合入迭代测试分支的基线和冲突"),
    "git-access": (git_access.main, "只读检查本机 Git 提交身份和业务仓库访问"),
    "git-deliver": (git_delivery.main, "用本机 Git 推送功能分支或按预检结果合入迭代测试分支"),
    "gitlab-mr": (gitlab_mr.main, "只读查询 GitLab 合并请求、评审列表和差异"),
    "jenkins-build": (jenkins_build.main, "读取 Jenkins Job 的最新或指定构建"),
    "troubleshoot": (troubleshoot_main, "只读排查测试和生产环境的应用日志与请求链路"),
    "closeout": (commands.closeout_main, "跨迭代父项预检及收尾"),
    "effort": (commands.effort_main, "工时对账及本人补登"),
    "release": (release.main, "核实指定修复与部署验收证据"),
    "release-mr": (release_mr.main, "生产发布验收后从生产分支向主干发起 GitLab 评审"),
    "doctor": (doctor.main, "核对当前构建、依赖、配置和安装目录"),
    "config": (settings.main, "查看当前团队配置"),
}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    parser = argparse.ArgumentParser(description="DevAssist · 本地开发工作流")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, (_, description) in COMMANDS.items():
        commands.add_parser(name, help=description)

    if argv and argv[0] in COMMANDS:
        command, *arguments = argv
        plugin_update.notify_on_use(command, arguments)
        run, _ = COMMANDS[command]
        options = {"commands": COMMANDS} if command == "doctor" else {}
        return run(arguments, prog=f"{parser.prog} {command}", **options)
    parser.parse_args(argv or ["--help"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
