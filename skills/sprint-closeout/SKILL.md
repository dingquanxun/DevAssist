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

## 父项预检与关单

```bash
python3 ../../yunxiao_cli.py closeout "$workitem"
```

按预检列出全部候选及链接、子项完成数、关联和依赖、未完成编号、未知范围。命令沿父关系上溯，包含其他项目、其他迭代的子孙。默认检查各候选直接关联和依赖，`--include` 可重复指定 ASSOCIATED、DEPEND_ON、DEPENDED_BY，传入时覆盖默认范围。按各项所在项目和工作项类型的工作流匹配完成态，用户指定完成状态名时传 `--done-name`。

数据不完整、未完成、已归档或已完成的父项不流转。只有用户明确授权发布总结并关闭指定父项，且预检合格，才给原命令加 `--apply "$parent_id" --summary "$summary"`，每次只操作一个候选的内部 ID。命令重新预检，按正文去重并回读评论 ID，状态变更前再查一次。报告 `operation` 及评论 ID。出现部分成功或未知结果时先回读，禁止直接重发。

## 工时对账与补登

用户问 Codex 实际运行了多久、使用了哪些模型或多少 Token 时，用[工作项用量](../task-usage/SKILL.md)核对。运行耗时包含工具等待，不能代替本人确认的云效工时。

```bash
python3 ../../yunxiao_cli.py effort "$workitem" --also "$other_workitem"
python3 ../../yunxiao_cli.py effort "$workitem" --task-target 10 --personal-target 6 --date "$work_date" --description "$description"
```

- 批量核算给 `sprint-items` 加 `--effort`。只加目标范围内各唯一工作项的自身工时。父子汇总值单列，个人投入按登记人 ID 核算，列出空值、权限和明细差异。
- 两个目标均为该事项整个周期的累计小时数。个人只补差额。日期使用 YYYY-MM-DD，说明使用实际工作内容。`--estimate-actual` 是实际投入估算，`--plan-hours` 是拟调整的预计工时。只给总目标不会登记个人明细。
- 默认预览。用户明确授权具体改动后，按所选参数加 `--apply`。计划值、个人登记和状态变更分别核验并报告。写入超时后先以记录 ID、登记人、日期、工时和说明核对结果，`pending_recheck` 需复核。禁止修改他人记录。
- [工时明细字段](https://help.aliyun.com/zh/yunxiao/developer-reference/listeffortrecords) · [工作流状态](https://help.aliyun.com/zh/yunxiao/developer-reference/getworkitemworkflow-get-a-list-of-the-status-of-the-work-item) · [工作项关系](https://help.aliyun.com/zh/yunxiao/developer-reference/listworkitemrelationrecords)

## 直接更新指定任务

以下操作适用于用户已指明的任务和字段。需要判断父项能否关闭时使用上面的预检。

1. 按编号或 ID 对照完工清单和实际工时来源。用户明确将某条业务或技术需求纳入收尾时，也查询 `Req` 类别或直接读该条需求。对要变更的工作项用 `projex-get-workitem` 重新核对类别、`sprint.id`、`space.id` 和当前状态。已取消或仍未验收的工作项留待处理。实际小时数取用户提供的记录、指定工时表或已存在的工时明细，缺失时列出待补项。
2. 用各任务自己的 `space.id` 和 `workitemType.id` 查状态工作流，在 `statuses` 里匹配「已完成」或用户指定的完成态，取 `id`。用同项目和类型的字段配置查名称为「实际工时」的可写字段 ID。
3. 用户要求填字段并完成任务时，用 `python3 ../../yunxiao_cli.py devops projex-update-workitem --id "$task_id" --biz-body "$body"`。形如 `{"status":"<已完成状态 ID>","<实际工时字段 ID>":"5.5"}`。仅提交尚需修改的字段。当用户只指定某一操作时，按该操作的范围写入。云效如要求先经过其他状态或填写字段，保留错误并说明具体条件。
4. 个人补登使用上面的 `effort`。只有用户明确要求更正已有本人明细时，才按确切的记录 ID 更新并核对原值。
5. 逐任务读回状态与工时。按来源项目报告已完成、原已完成、待补和失败的条目。写冲突或请求中断后按最新值补剩余操作，已有相同工时明细直接复用。
