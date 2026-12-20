# Projex CLI 公共用法

在各技能目录中，所有单列的 `projex-*`、`base-*` 和 `flow-*` 操作统一以 `python3 ../../yunxiao_cli.py devops` 开头。也可以从本文件定位到[插件入口](../../../yunxiao_cli.py)后使用绝对路径。下文的 Shell 变量代表已解析的参数，传递工作项标题、描述、评论或 JSON 时按单个参数传入。只查看命令帮助时可用 `aliyun devops <操作名> --help`。

## 连接

- 用 `aliyun plugin list` 检查 `aliyun-cli-devops`，用 `aliyun devops version` 验证。缺少云效命令时安装 `aliyun plugin install --names aliyun-cli-devops`。[阿里云 CLI 安装](https://help.aliyun.com/zh/cli/install-update-alibaba-cloud-cli)
- 桌面端使用系统凭据库，直接调用共享 CLI 的工作流命令或 `devops` 子命令。先用 `doctor` 看配置状态，再用只读请求验证访问权限。桌面账号不要求当前对话的环境中有 Token。
- 尚未配置时，提示本人在本机运行安装结果里的 `configure_token.py`，选 1 配置云效，也可按需选择 GitLab 和 Jenkins。不要索取、打印或复制 Token。未配置桌面账号时仍支持原有云效环境变量。

## 解析项目、人员和字段

用 [共享 CLI](../../../yunxiao_cli.py) 的 `config` 查询 `businessProject`、`developmentProject` 和 `gitlabHost`。用户指定项目时使用指定项目。团队配置由本机的 `~/.config/yunxiao-plugin/config.json` 或 `YUNXIAO_CONFIG_PATH` 提供。

| 目标 | 如何定位 |
| --- | --- |
| 项目和项目集 | 用 `projex-search-projects --conditions "$conditions" --page 1 --per-page 20` 按名称搜索，然后精确匹配 `name` 并取 `id`。项目集用 `projex-search-programs --name "$name"`。 |
| 工作项 | 从用户链接提取组织和工作项标识。用 `projex-get-workitem --id "$item_id"` 读取详情。若只给页面编号，在已知来源项目或项目集中用 `projex-search-workitems` 分页匹配 `serialNumber`，再用结果中的 `id`。`space.id` 是工作项的实际来源项目，`sprint.id` 是迭代 ID。 |
| 负责人 | 用户说「我」时用 `base-get-user-by-token` 识别当前账号。人员按 `base-search-members --query "$name"` 查找并核对返回的用户 ID。遇到同名人员或多个目标时使用链接、编号或用户补充的信息消歧。 |
| 工作项类型 | `projex-list-workitem-types --id "$project_id" --category Req` 或 `--category Task`。选取启用且符合目标名称的类型，例如「技术类需求」。 |
| 字段和状态 | 用 `projex-get-workitem-type-field-config --project-id "$project_id" --id "$type_id"` 读取字段 `id`、`format`、`required`、`defaultValue` 和 `options`。状态用 `projex-get-workitem-workflow --project-id "$project_id" --id "$type_id"` 的 `statuses`，写入匹配状态的 `id`。 |
| 迭代 | `projex-list-sprints --id "$sprint_project_id" --name "$name" --page 1 --per-page 20`，按名称、日期和归属选定后用 `projex-get-sprint --project-id "$sprint_project_id" --id "$sprint_id"` 读取详情。名称可能跨项目重复。 |

`projex-search-projects` 的项目名称条件使用以下结构。替换 `value` 后用 JSON 序列化保留项目名中的字符，再将整个字符串作为 `--conditions` 的参数。

```json
{"conditionGroups":[[{"fieldIdentifier":"name","className":"string","format":"input","operator":"BETWEEN","value":["项目研发"],"toValue":null}]]}
```

`projex-search-workitems` 按标题找候选时，条件使用 `fieldIdentifier: subject`、`className: string`、`format: input`、`operator: CONTAINS` 和标题关键字数组 `value`。遇到结果多页，用 `--page` 与 `--per-page`，再按完整标题或编号核对。[项目查询](https://help.aliyun.com/zh/yunxiao/developer-reference/searchprojects) · [工作项查询](https://help.aliyun.com/zh/yunxiao/developer-reference/searchworkitems)

## 写入和复核

- 新建工作项时为选定类型满足必填字段。`--custom-field-values` 接受单个 JSON 对象，自定义字段键来自项目的字段配置，标量值使用字符串，选项值取配置中的值。必填字段均有默认值或已通过专用参数提供时，补充字段可传 `{}`。更新时用 `projex-update-workitem --id "$item_id" --biz-body "$body"`，将发生变化的字段及新值序列化为 JSON。日期沿用该字段的格式，已有值可从 `customFieldValues[].values[].identifier` 与 `displayValue` 核对。[创建工作项](https://help.aliyun.com/zh/yunxiao/developer-reference/createworkitem) · [更新工作项](https://help.aliyun.com/zh/yunxiao/developer-reference/updateworkitem)
- 查询关联时用 `projex-list-workitem-relation-records --id "$item_id" --relation-type ASSOCIATED` 或 `SUB`。返回的 `resourceId` 是对方工作项的 ID，关联记录本身也有一个 `id`。[关联项查询](https://help.aliyun.com/zh/yunxiao/developer-reference/listworkitemrelationrecords)
- 写入以用户请求的资源和操作为准。已具备目标值时可直接引用现有记录。遇到超时，先用详情、关联列表、评论列表或工时明细确认是否已经生效，再决定是否重试。分步操作部分成功时，返回已写入的记录 ID 和补做所需的信息。
- 「预计工时」「实际工时」可为工作项的浮点字段。「预计工时汇总」「实际工时汇总」由云效汇总。用户请求登记工时明细时使用相应的工时 API，并按人员和日期核对已存在的明细。[登记工时](https://help.aliyun.com/zh/yunxiao/user-guide/registration-work)
