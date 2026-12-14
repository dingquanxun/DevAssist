---
name: sprint-setup
description: 创建云效迭代时登记各应用的 GitLab test 分支，或为已有迭代补登记。用于建迭代、填写本轮测试分支和为 Coding Agent 开工准备分支。
---

# 创建迭代与登记 test 分支

按 [Projex CLI 公共用法](../yunxiao-workflow/references/projex.md) 解析归属项目的 ID。每个应用接收「应用名 + GitLab 分支链接」，也可接收「应用名 + GitLab 仓库链接 + 分支名」。应用名用团队派工时使用的称呼。

按用户明确要求执行 [共享 CLI](../../yunxiao_cli.py) 的 `sprint-setup` 对应模式。脚本先核对所有远端分支，再写云效迭代描述里的分支表，并读回结果。遇到已有不同目标的同名应用时，报告具体冲突。出现写入结果不明确时，按项目和迭代 ID 或准确名称读回确认。

分支表使用应用、完整仓库链接和分支名。超过云效命令行接口的 100 字符上限时，展示实际字符数、网页直达链接和可复制描述，供用户在网页保存。

## 创建迭代同时登记

收集迭代名称、计划起止日期、负责人和要登记的应用，按用户提供的信息填迭代目标。解析负责人 ID，遇到重名用用户给出的进一步信息核对。脚本把分支表和描述作为同一次创建请求提交。

```bash
python3 ../../yunxiao_cli.py sprint-setup create \
  --project-id "$project_id" --name "$sprint_name" \
  --start-date "$start_date" --end-date "$end_date" --owner "$owner_id" \
  --description "$sprint_goal" \
  --branch 'API' "$api_branch_url" \
  --branch 'Web' "$web_repo_url" "$web_branch"
```

## 给已有迭代补登记

从迭代链接读项目和迭代标识，或按项目与准确的迭代名查找。确认迭代 ID 后执行补登记。脚本保留原有说明和其他应用，提交必填的原名称和合并后的描述，读回核对起止时间的毫秒值及负责人。读回发现字段变化时，展示原值、新值和迭代链接供核对。 [云效更新迭代](https://help.aliyun.com/zh/yunxiao/developer-reference/updatesprint)

```bash
python3 ../../yunxiao_cli.py sprint-setup register \
  --project-id "$project_id" --sprint-id "$sprint_id" \
  --branch 'API' "$api_branch_url"
```

路径相对于本技能目录。每个应用传一个 `--branch`。完成后回报迭代名称、ID 和每个应用已核对的分支链接，供[生成开工任务](../agent-start/SKILL.md)使用。
