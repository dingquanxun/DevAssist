---
name: sprint-closeout
description: 核对云效跨项目迭代的任务，按各来源项目工作流设置已完成，填入实际工时或登记个人工时明细。用于迭代验收、工时补录和收尾。
---

# 迭代收尾和实际工时

按 [Projex CLI 公共用法](../yunxiao-workflow/references/projex.md) 解析迭代与来源项目或项目集。用户要全量收尾时，用 [共享 CLI](../../yunxiao_cli.py) 的 `sprint-items` 列出目标迭代内任务，覆盖全部已明确的来源。也可传 `--program "$program_id"` 汇总项目集。示例中的路径相对于本技能目录。

```bash
python3 ../../yunxiao_cli.py sprint-items --sprint-id "$sprint_id" \
  --project "$first_project_id" --project "$second_project_id" --category Task
```

1. 按编号或 ID 对照完工清单和实际工时来源。用户明确将某条业务或技术需求纳入收尾时，也查询 `Req` 类别或直接读该条需求。对要变更的工作项用 `projex-get-workitem` 重新核对类别、`sprint.id`、`space.id` 和当前状态。已取消或仍未验收的工作项留待处理。实际小时数取用户提供的记录、指定工时表或已存在的工时明细，缺失时列出待补项。
2. 用各任务自己的 `space.id` 和 `workitemType.id` 查状态工作流，在 `statuses` 里匹配「已完成」或用户指定的完成态，取 `id`。用同项目和类型的字段配置查名称为「实际工时」的可写字段 ID。
3. 用户要求填字段并完成任务时，用 `aliyun devops projex-update-workitem --id "$task_id" --biz-body "$body"`。形如 `{"status":"<已完成状态 ID>","<实际工时字段 ID>":"5.5"}`。仅提交尚需修改的字段。当用户只指定某一操作时，按该操作的范围写入。云效如要求先经过其他状态或填写字段，保留错误并说明具体条件。
4. 用户明确要登记个人实际工时明细时，先用 `projex-list-effort-records --id "$task_id"` 按本人、日期、小时数和描述核对，再用 `projex-create-effort-record --id "$task_id" --actual-time "$hours" --gmt-start "$start_date" --gmt-end "$end_date" --description "$description"` 登记。需要修正现有记录时，使用 `projex-update-effort-record --workitem-id "$task_id" --id "$effort_id"` 和对应的小时、日期参数。个人令牌用于记录当前账号自己的明细。[云效工时规则](https://help.aliyun.com/zh/yunxiao/user-guide/registration-work)
5. 逐任务读回状态与工时。按来源项目报告已完成、原已完成、待补和失败的条目。写冲突或请求中断后按最新值补剩余操作，已有相同工时明细直接复用。
