---
name: agent-start
description: 输入云效工作项链接和涉及的应用，查实际所属迭代登记的 GitLab test 分支并生成可交给任意 Coding Agent 的开工任务。用于准备开发、派工和生成开工指令。
---

# 生成 Coding Agent 开工任务

收集工作项分享链接和本次涉及的应用名。用 [共享 CLI](../../yunxiao_cli.py) 的 `agent-start` 生成任务。以下路径相对于本技能目录，每个应用传一个 `--app` 参数。

```bash
python3 ../../yunxiao_cli.py agent-start '云效工作项分享链接' --app 'API' --app 'Web'
```

脚本使用 `aliyun devops` 查工作项和所属迭代，读取迭代描述中的分支表，再用 `glab` 或本机 Git 凭据核对企业 GitLab 中的分支。成功时把完整任务正文作为一个可复制的文本块交给用户。失败时说明具体缺项，请迭代负责人核对登记或权限。只有全部应用均核对通过时才有可派发的任务。

## 迭代描述中的登记格式

迭代负责人可用 [创建迭代与登记 test 分支](../sprint-setup/SKILL.md) 生成这张表。在云效迭代描述的「本轮测试分支」下，每个应用一行，带上完整的 GitLab 仓库链接和目标分支。

| 应用 | 仓库 | 分支名 |
| --- | --- | --- |
| API | `https://gitlab.example.com/example-team/api` | `test-example` |

示例中的仓库、应用和分支以实际登记为准。相同应用在同一个迭代有一条登记。
