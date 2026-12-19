---
name: task-breakdown
description: 把云效技术需求拆成可独立验收的子任务，确定负责人、依赖关系和预计工时。用于任务拆分、录入子任务、补录或调整估时。
---

# 拆任务和估时

用 [Projex CLI 公共用法](../yunxiao-workflow/references/projex.md) 读取父技术需求、验收条件、现有子项及任务类型。父项的研发方案决定拆分范围，用户要求变更其他项目的任务时按明确范围执行。

1. 先用 `projex-list-workitem-relation-records --id "$requirement_id" --relation-type SUB` 查现有子项。以任务标题、父项和交付物核对重复。拆分结果给出任务、交付物或验收点、负责人、依赖和预计小时数。用户要估算时标明关键假设，并汇总子任务的预计工时。
2. 用户要求录入时，在父需求实际归属项目查已启用的任务类型。用 `projex-list-workitem-relation-workitem-types --id "$requirement_type_id" --relation-type SUB` 核对可关联类型，再读任务的必填字段和预计工时字段 ID。

   ```bash
   python3 ../../yunxiao_cli.py devops projex-create-workitem --space-id "$source_project_id" \
     --workitem-type-id "$task_type_id" --parent-id "$requirement_id" \
     --assigned-to "$owner_id" --subject "$subject" --format-type MARKDOWN \
     --description "$description" --custom-field-values "$fields"
   ```

3. 填预计工时字段时，在 `fields` 放入 `{"<预计工时字段 ID>":"4.5"}` 这类标量。已有子任务可用 `projex-update-workitem --id "$task_id" --biz-body "$body"` 更新目标字段。子任务已估时的父项总量使用汇总计算，避免再把相同工时填到父项。
4. 用户明确要求登记预计工时明细时，先用 `projex-list-estimated-efforts --id "$task_id"` 核对记录，再用 `projex-create-estimated-effort --id "$task_id" --owner "$owner_id" --spent-time "$hours" --description "$description"` 登记。同一条估时需要修正时，用 `projex-update-estimated-effort --workitem-id "$task_id" --id "$record_id"` 及相同必填参数更新。
5. 读回子项父关系和工时。若某个子项已创建但工时写入失败，返回任务 ID，后续只补该字段或明细。排期使用[迭代排期](../sprint-planning/SKILL.md)。
