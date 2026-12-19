---
name: requirement-intake
description: 从云效业务需求池承接产品需求，在研发项目新建或复用技术类需求并建立跨项目关联。用于业务转技术、研发承接和补建需求关联。
---

# 业务需求转技术需求

用 [Projex CLI 公共用法](../yunxiao-workflow/references/projex.md) 定位源需求和目标研发项目。用户未指定项目时，从本地配置读取 `businessProject` 和 `developmentProject`。创建时选启用的「技术类需求」。需求原文提供业务目标、验收条件和范围，技术需求记录实现方案、技术验收点和来源编号或链接。

1. 在源业务需求上查 `projex-list-workitem-relation-records --id "$source_id" --relation-type ASSOCIATED`。按 `resourceId` 读取关联项，检查研发项目 `space.id` 与「技术类需求」的类型 ID。若发现已有技术需求，优先复用。曾创建后关联失败时，也按当前标题和描述中的源需求编号查找目标项目里的候选。
2. 用户要方案时给出需求草稿。用户要求创建时，解析研发负责人，查目标项目的类型和必填字段，再创建需求。负责人按请求或用户明确指定的默认值填写。

   ```bash
   python3 ../../yunxiao_cli.py devops projex-create-workitem --space-id "$development_project_id" \
     --workitem-type-id "$technical_type_id" --assigned-to "$owner_id" \
     --subject "$subject" --format-type MARKDOWN --description "$description" \
     --custom-field-values "$required_fields"
   ```

3. 用创建返回的 `id` 或已找到的技术需求 ID 建立 `ASSOCIATED` 关系。业务与技术需求各自保留原归属，关联关系用于追溯来源。

   ```bash
   python3 ../../yunxiao_cli.py devops projex-create-workitem-relation-record --id "$technical_id" \
     --relation-type ASSOCIATED --workitem-id "$source_id"
   ```

4. 读回详情及关联，返回双方编号、项目、关联结果和可用链接。如果只缺关联，后续用同一个技术需求 ID 补建。任务拆分使用[任务拆分技能](../task-breakdown/SKILL.md)。
