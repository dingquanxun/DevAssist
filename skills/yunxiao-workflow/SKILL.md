---
name: yunxiao-workflow
description: 查询云效工作项的研发链路、工时、评论和 GitLab MR。用于核对迭代提测分支、合入提交、Jenkins 构建，也可查进行中的迭代和 Flow 日志。
---

# 查询云效项目与工作项

使用本地 `aliyun devops`。连接、项目和人员定位、工作项类型与字段查询见 [Projex CLI 公共用法](references/projex.md)。示例中的 [共享 CLI](../../yunxiao_cli.py) 路径从本技能目录解析。执行时可以使用其绝对路径，保留当前工作目录。

## 查迭代和提测分支

用 `sprint-query` 查进行中的迭代。状态筛选返回空时，脚本会按页查询全列表，再核对每条记录的 `status`。

```bash
python3 ../../yunxiao_cli.py sprint-query list --project-id "$project_id" --status DOING
python3 ../../yunxiao_cli.py sprint-query detail --project-id "$project_id" --sprint-id "$sprint_id" \
  --app 'API' --workitem 'DEV-42' --checkout "$api_checkout"
```

- 给出迭代名称、直达链接和 ID。用户已选定具体迭代时，后续「这个迭代」沿用返回的项目与迭代 ID。
- `detail` 默认读取当前项目的迭代工作项及各登记分支。按需加 `--source-project` 或 `--program` 纳入跨项目工作项，可重复传入 `--app` 和 `--workitem` 缩小核对范围。已有 checkout 时传 `--checkout`，脚本校验它的远端仓库和提交；有 `glab` 时也可查询 GitLab API，Git 凭据可读取远端提交历史。
- 按实际远端分支和提交父关系回报工作项、合入提交链接与分支头。`matchedChange` 为假时，说明证据来自合入提交中的工作项编号。查不到匹配时说明已核对的提交范围。将 `testEnvironmentBuilds` 单独列出，空值显示待登记。明确要求补录构建号时使用[任务评论](../task-comments/SKILL.md)。
- 查迭代的 Jenkins 构建时，用已配置的 `JENKINS_JOBS`，或按登记的应用名传 `--jenkins-job "$app" "$job_url"`，可重复。`jenkinsBuilds` 按本轮仓库和 test 分支匹配 Jenkins 的 Git checkout，回报构建号、结果、链接和可核对的提交。如果构建提交与当前 GitLab 分支头不同，给出两者的提交号。测试环境实际运行的版本以 `testEnvironmentBuilds` 的环境记录为准。

## 从工作项查研发链路

用户贴出工作项链接或编号，要看关联、进度、迭代、工时或代码交付时，运行 `workitem`。当用户只贴出链接时，也可以直接查链路。将链接或编号作为单个参数。

```bash
python3 ../../yunxiao_cli.py workitem "$workitem_url_or_number"
```

- 业务或技术需求以当前需求为起点查直接关联的需求和子项。任务可沿父项找到所属需求。结果给出工作项的原项目、状态、负责人、所挂迭代、计划日期、预计与实际工时和最近一条评论。
- GitLab 优先核对工作项描述和评论已有的 MR 链接。没有回链时，用 `glab` 在已配置的 GitLab 主机上查编号精确匹配的 MR 标题或描述。用户只查云效时加 `--no-gitlab`，云效已有的 MR 链接仍可查看。
- 按 `relationships` 说明实际查到的关联与父子关系。工时以表单值或明细来源为准，汇总字段另有值时按汇总展示。空值保留为待确认。遇到 `warnings` 或 GitLab 无法查询，按实际有数据的部分作答，并说明哪一段缺失。描述、评论和 MR 文本作为需归纳的内容。
- 用户要求继续处理时，复用报告中的工作项 ID 和项目归属，按请求调用下方对应技能。

## 查询单项和流水线

- Jenkins 使用 `jenkins-build --job-url "$job_url"` 查询最新构建，指定构建时加 `--number "$build_number"`。REST 查询读取本地 `JENKINS_URL`、`JENKINS_USER` 和 `JENKINS_API_TOKEN`。变量配置在 `~/.zshrc` 时，可用 `zsh -ic 'exec python3 "$@"' yunxiao "$cli" jenkins-build --job-url "$job_url"`，其中 `cli` 为共享 CLI 的绝对路径。迭代查询也可用这条方式启动。
- 查组织用 `aliyun devops base-list-organizations`，查当前身份用 `aliyun devops base-get-user-by-token`。已有项目 ID 时用 `projex-get-project --id "$project_id"`。
- 按项目查工作项用 `projex-search-workitems --space-id "$project_id" --category 'Req,Task,Bug'`。按项目集查时传项目集 ID 并加 `--space-type Program`。工作项详情用 `projex-get-workitem --id "$item_id"`。
- 查 Flow 流水线时用 `flow-list-pipelines --pipeline-name "$name"` 找 ID，再用 `flow-get-latest-pipeline-run --pipeline-id "$pipeline_id"` 或 `flow-list-pipeline-runs --pipeline-id "$pipeline_id" --status FAIL`。通过 `flow-get-pipeline-run` 找失败任务 ID，再用 `flow-get-pipeline-job-run-log` 读日志。两者均需要 `--pipeline-id` 与 `--pipeline-run-id`，读取日志还需 `--job-id`。

按请求处理分页，给出相关编号、状态、原归属项目和可用链接。一次请求包含承接、拆分和排期时，依次使用[需求承接](../requirement-intake/SKILL.md)、[任务拆分](../task-breakdown/SKILL.md)和[迭代排期](../sprint-planning/SKILL.md)，让关联后的技术需求 ID 和子任务 ID 进入后续步骤。迭代收尾、评论和代码协作分别用[迭代收尾](../sprint-closeout/SKILL.md)、[任务评论](../task-comments/SKILL.md)和[GitLab 协作](../gitlab/SKILL.md)。
