---
name: sprint-planning
description: 用云效 CLI 制定排期、写入计划日期并把技术需求、业务需求或任务安排到指定开发迭代。适用于跨项目和项目集的迭代规划。
---

# 迭代排期

按 [Projex CLI 公共用法](../yunxiao-workflow/references/projex.md) 解析目标迭代的归属项目、迭代 ID、计划周期和锁定状态。工作项可来自多个研发或业务项目，分别读取各项的 `space.id`、当前 `sprint.id`、类型、负责人和预计工时。按用户指定的项目或项目集查询，本地配置中的业务和研发项目可作为来源。

查询进行中的迭代用 [共享 CLI](../../yunxiao_cli.py) 的 `sprint-query list --project-id "$project_id" --status DOING`，给出返回的直达链接，并沿用用户选定的迭代 ID。

## 查询和拟排期

汇总目标迭代时，运行 `sprint-items`。按来源传入多个 `--project`，或传一个能覆盖来源的 `--program`。工具按实际 `sprint.id` 匹配、按工作项 ID 去重，并保留来源项目。示例中的路径相对于本技能目录。

```bash
python3 ../../yunxiao_cli.py sprint-items --sprint-id "$sprint_id" \
  --project "$first_project_id" --project "$second_project_id"
```

按用户选择的工作项排序，结合依赖、负责人、预估和迭代周期拟计划。已拆分的需求一起展示子任务，仅安排请求覆盖的工作项。已有估时汇总时避免同时累计父项和子项。报告列出本次查询的来源，来源或分页未覆盖时说明范围。

## 写入排期

1. 用户要求更新时，逐项查来源项目与工作项类型的字段配置，解析「迭代」「计划开始时间」「计划完成时间」等实际字段 ID。仅写入请求涉及的日期。目标迭代锁定或已归档时，说明状态并定位用户可选的目标。
2. 用 `python3 ../../yunxiao_cli.py devops projex-update-workitem --id "$item_id" --biz-body "$body"` 更新。请求体把 `sprint` 指向真实迭代 ID，同时写入需要修改的计划日期字段。例如 `{"sprint":"<目标迭代 ID>","<计划完成时间字段 ID>":"<计划日期>"}`。跨项目使用工作项本身的 ID 和原项目字段定义。
3. 读回工作项，核对 `sprint.id`、原 `space.id` 和请求中的日期。若云效拒绝跨项目分配或目标迭代对来源项目不可用，记录该项错误与原迭代。用户要汇总各项目分别落地的同一排期时，按各自真实迭代 ID 分别查，再合并可见进度。
