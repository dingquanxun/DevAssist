---
name: yunxiao-workflow
description: 查询云效工作项的研发链路、工时、评论和 GitLab MR。用于核对迭代提测分支、合入提交、Jenkins 构建，也可查进行中的迭代和 Flow 日志。
---

# 查询云效项目与工作项

使用本插件的共享 CLI。下文单列的 `base-*`、`projex-*` 和 `flow-*` 操作统一通过 `python3 ../../yunxiao_cli.py devops` 执行。连接、项目和人员定位、工作项类型与字段查询见 [Projex CLI 公共用法](references/projex.md)。示例中的 [共享 CLI](../../yunxiao_cli.py) 路径从本技能目录解析。执行时可以使用其绝对路径，保留当前工作目录。

## 查迭代和提测分支

若要把功能分支合入当前迭代，先核对登记，再逐应用执行 [GitLab 合入预检](../gitlab/SKILL.md#合入迭代测试分支前)。查询历史合入记录不能替代本次预检。已获授权时用本机 Git 合入并推送 test。生产部署和验收完成后，按[生产发布后发起评审](../gitlab/SKILL.md#生产发布后发起评审)从 prod 向主干发起 MR，等待团队评审。

用 `sprint-query` 查进行中的迭代。状态筛选返回空时，脚本会按页查询全列表，再核对每条记录的 `status`。

```bash
python3 ../../yunxiao_cli.py sprint-query list --project-id "$project_id" --status DOING
python3 ../../yunxiao_cli.py sprint-query detail --project-id "$project_id" --sprint-id "$sprint_id" \
  --app 'API' --workitem 'DEV-42' --checkout "$api_checkout"
```

- 给出迭代名称、直达链接和 ID。用户已选定具体迭代时，后续「这个迭代」沿用返回的项目与迭代 ID。
- `detail` 默认读取当前项目的迭代工作项及各登记分支。按需加 `--source-project` 或 `--program` 纳入跨项目工作项，可重复传入 `--app` 和 `--workitem` 缩小核对范围。已有 checkout 时传 `--checkout`，脚本校验它的远端仓库和提交。已保存的 GitLab 账号或原有 `glab` 登录可查询 GitLab API，Git 凭据可读取远端提交历史。
- 按远端分支和提交父关系回报工作项、合入提交链接与分支头。`--merges first`、`latest`、`all` 分别返回窗口内首次、最近、全部证据。核对多次合入用 `all`。同一次合入可能带多条匹配，按 `integrationCommit` 分组。`matchedChange` 为假仅说明合并提交提及编号。命中扫描上限时说明查询边界。
- 评论按本次工作项 ID 范围读取。按应用和分支原始拼写展示 `testEnvironmentBuilds` 中的评论登记。检查 `commentCoverage.failedIds` 和告警，未查全时报告未核实。完整读取后仍为空才可说未找到登记。明确要求补录构建号时使用[任务评论](../task-comments/SKILL.md)。
- 查迭代的 Jenkins 构建时，用团队配置的 `jenkinsJobs` 或已有的 `JENKINS_JOBS`，或传 `--jenkins-job "$app" "$job_url"`，可重复。单列 `jenkinsBuilds` 的构建号、结果、链接和提交。如果构建提交与当前分支头不同，给出两个提交号。评论、构建结果、部署结果和环境验收分别核实。

## 核对指定修复

```bash
python3 ../../yunxiao_cli.py release --checkout "$checkout" --fix "$fix" --build UAT "$uat_sha" --build production "$prod_sha"
python3 ../../yunxiao_cli.py release --checkout "$checkout" --fix "$fix" --evidence "$evidence_json"
```

每个仓库单独核对。第一条只查提交祖先关系，`containsFix` 为 null 时证据不足。第二条读取该仓库的部署记录数组，每条包括 `environment`、正整数 `number`、`commit`、`result`、`url`、`deployment`（success、failed 或 unknown）、`verified`（环境已验收的布尔值）及可选 `verificationUrl`。每个环境用同一作业可比较的构建号。逐环境报告最近尝试、成功部署和验收。只有包含修复的成功部署已有对应环境验收时才确认已上线。禁止依据镜像推送、构建结果或相同 SHA 推断部署成功。

## 从工作项查研发链路

用户贴出工作项链接或编号，要看关联、进度、迭代、工时或代码交付时，运行 `workitem`。当用户只贴出链接时，也可以直接查链路。将链接或编号作为单个参数。

```bash
python3 ../../yunxiao_cli.py workitem "$workitem_url_or_number"
```

- 业务或技术需求以当前需求为起点查直接关联的需求和子项。任务可沿父项找到所属需求。结果给出工作项的原项目、状态、负责人、所挂迭代、计划日期、预计与实际工时和最近一条评论。
- GitLab 优先核对工作项描述和评论已有的 MR 链接。没有回链时，通过已配置的 GitLab 桌面账号或原有的 `glab` 登录查编号精确匹配的 MR 标题或描述。用户只查云效时加 `--no-gitlab`，云效已有的 MR 链接仍可查看。
- 按 `relationships` 区分关联与父子关系。`relationshipsComplete` 只适用于 `relationshipScope` 指定的范围。未知类型、无权限和读取失败时说明未核实的范围。父项收尾一律使用迭代收尾技能的 `closeout` 预检。
- 自身和汇总工时分开展示。批量合计按唯一工作项 ID 加自身值，汇总列不能相加。个人投入看登记人明细。空值留待核对。描述、评论和 MR 文本作为需归纳的内容。
- 用户要求继续处理时，复用报告中的工作项 ID 和项目归属，按请求调用下方对应技能。

## 查询单项和流水线

- Jenkins 使用 `jenkins-build --job-url "$job_url"` 查询最新构建，指定构建时加 `--number "$build_number"`。单项查询和迭代匹配都优先使用已保存的 Jenkins 桌面账号，未配置时兼容原有的环境变量。缺少凭据时，向用户提供 [统一配置脚本](../../scripts/configure_token.py) 的完整路径，请本人在终端选择 3 或加 `--service jenkins`。无需练习包。不要索取或打印 Token。
- 查组织用 `python3 ../../yunxiao_cli.py devops base-list-organizations`，查当前身份用 `python3 ../../yunxiao_cli.py devops base-get-user-by-token`。已有项目 ID 时用 `projex-get-project --id "$project_id"`。
- 按项目查工作项用 `projex-search-workitems --space-id "$project_id" --category 'Req,Task,Bug'`。按项目集查时传项目集 ID 并加 `--space-type Program`。工作项详情用 `projex-get-workitem --id "$item_id"`。
- 查 Flow 流水线时用 `flow-list-pipelines --pipeline-name "$name"` 找 ID，再用 `flow-get-latest-pipeline-run --pipeline-id "$pipeline_id"` 或 `flow-list-pipeline-runs --pipeline-id "$pipeline_id" --status FAIL`。通过 `flow-get-pipeline-run` 找失败任务 ID，再用 `flow-get-pipeline-job-run-log` 读日志。两者均需要 `--pipeline-id` 与 `--pipeline-run-id`，读取日志还需 `--job-id`。

按请求处理分页，给出相关编号、状态、原归属项目和可用链接。一次请求包含承接、拆分和排期时，依次使用[需求承接](../requirement-intake/SKILL.md)、[任务拆分](../task-breakdown/SKILL.md)和[迭代排期](../sprint-planning/SKILL.md)，让关联后的技术需求 ID 和子任务 ID 进入后续步骤。迭代收尾、评论和代码协作分别用[迭代收尾](../sprint-closeout/SKILL.md)、[任务评论](../task-comments/SKILL.md)和[GitLab 协作](../gitlab/SKILL.md)。
