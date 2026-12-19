---
name: task-comments
description: 读取、起草或发布云效任务评论，支持进展同步、阻塞说明、验收反馈、回复以及 GitLab 链接回填。
---

# 云效任务评论

按 [Projex CLI 公共用法](../yunxiao-workflow/references/projex.md) 解析任务编号或链接，用 `python3 ../../yunxiao_cli.py devops projex-get-workitem --id "$task_id"` 核对归属和标题。用 `python3 ../../yunxiao_cli.py devops projex-list-workitem-comments --id "$task_id"` 查看上下文、已存在的相同内容和回复所需的父评论 ID。

- 起草评论时保留用户给定的信息。根据需要写明已完成的工作、当前阻塞、下一步、验证结果及 MR 链接。用户提供了准确原文时按原文发布。
- 用户要求登记测试环境实际构建号时，在指定工作项的评论中单列 `测试环境构建 | 应用名 | test 分支名 | 环境名 | 实际构建号`。以测试环境回读或用户明确确认的值为准，来源链接放在另起一行。迭代查询会按应用和分支关联这条记录。
- 用户要求发布时，按一个参数传入完整 Markdown。回复已有评论时加 `--parent-id "$parent_comment_id"`。

  ```bash
  python3 ../../yunxiao_cli.py devops projex-create-workitem-comment --id "$task_id" \
    --format-type MARKDOWN --content "$comment"
  ```

- 发布后返回任务编号和可用的评论 ID，必要时读回列表。超时后先核对同一任务、作者、内容和父评论，确认是否成功再重发。
