---
name: task-usage
description: 按云效账号和工作项记录或查询本机 Codex 运行耗时和多 Agent 的 Token 消耗。按 Agent、模型或两者组合汇总。关联任务中调用 pi、Kimi 或 Antigravity（agy），或用户要求开始、切换或停止统计，查询人员或任务的用量，检查团队用量上传状态或补传时使用。
---

# 按工作项查看多 Agent 用量

用[插件入口](../../yunxiao_cli.py)执行，下面路径相对于本技能目录。不要把整份对话、提示词或工具输出读进聊天。统计默认只保存在本机。

## 查询

```bash
python3 ../../yunxiao_cli.py task-usage status
python3 ../../yunxiao_cli.py task-usage report
python3 ../../yunxiao_cli.py task-usage report --summary
python3 ../../yunxiao_cli.py task-usage report --by-user
python3 ../../yunxiao_cli.py task-usage report "$workitem_number" --details
```

- 用户说「这个任务」时先查当前关联。查全部或多个工作项时用 report。查询已有记录不需要登录云效。按内部 ID 或编号筛选，有重号时按 scope 分开展示，必要时用 --scope 限定。
- 用户按人查用量时用 report --by-user，按组织或实例范围和云效用户 ID 汇总。按工作项查个人明细时用该项的 byUser。展示组织名称、云效用户 ID、耗时和总 Token，按需列出设备 ID。相同账号跨设备合并，未关联的轮次单列，不按设备数推算人数。
- 工作项展示编号和标题。汇总给出轮次、Codex 运行时长、总 Token 和模型。按要求给出每轮时间、状态、模型和 Token。中断轮次单列。时长是各轮运行时间之和，包含等待工具执行的时间，轮次之间的空闲不计。不要将其写入云效人工工时。
- 默认按工作项展示。需要跨工作项总览时用 report --summary。totalTokens 是已知总量。byAgent、byModel、byAgentModel 分别按 Agent、模型和两者组合展示同一批用量，每个视图都包含总量中的同一笔消耗。不要把这些视图或缓存、推理细项再加到总数里。多个 Agent 同用一个模型时，按模型合并，按组合分开。
- turnCount 和 durationMs 只累计主对话已结束的轮次。agentRecords 统计子会话和外部工具的用量记录数，一次调用可能有多条。pendingTurns 是仍在进行的轮次，已完成的子调用可能先计入。missingTokenRecords 表示用量未知，partialTokenRecords 表示仅有部分数据。缺失模型单列为未知，不能填零或推算。unsyncedSessions 非零时说明未能同步的对话数。

## 调用其他 Agent

仅在用户已授权执行相应工具且当前对话已关联工作项时，从下列命令中选需要的一条。将 yunxiao_cli 设为[插件入口](../../yunxiao_cli.py)的绝对路径，保留业务工作目录和用户指定的参数。不需要再次输入工作项编号或云效账号。

```bash
python3 "$yunxiao_cli" task-usage run pi --no-session -p "$prompt"
python3 "$yunxiao_cli" task-usage run kimi -p "$prompt"
python3 "$yunxiao_cli" task-usage run agy -p "$prompt"
```

- run 补齐对应的 JSON 输出选项，转发命令输出和退出码。只向工具提供任务必要且获准发送的内容。缺少计量时保留未知，不要为补数据重复执行任务。不要为采集用量另装工具、切换模型或扩大执行权限。
- Codex 派生子会话按父子关系记入发起时的工作项。已独立打开的对话需要单独关联。未经过 run 的简单非交互调用，只有在 Codex 留下可核对的执行事件及结构化用量或会话标识时才可能补齐。不要扫描其他对话或按时间猜配。

## 关联和停止

```bash
python3 ../../yunxiao_cli.py task-usage start "$workitem_url"
python3 ../../yunxiao_cli.py task-usage stop
python3 ../../yunxiao_cli.py task-usage stop --after-turn
```

已授权的正式开工可通过 [agent-start](../agent-start/SKILL.md) 自动关联。单独开始或切换时使用 start，支持链接、编号或 ID。只查询用量时不要自动绑定。一个对话的一轮只能归一个工作项，切换从当前轮生效。用户单独要求停止或转到无关工作时执行 stop，保留已结束的轮次。当前轮还做了开发工作并要收尾时用 stop --after-turn，结束后再结算这一轮。别把未关联的历史对话猜配给工作项。

关联时读取当前云效账号，记录用户 ID、组织名称、设备 ID、工作项编号和标题。切换账号后重新关联。遇到账号未核实的提示，告知后续用量将单列，查不到组织名称时保留未知。不要拿工作项负责人或当前登录账号补写历史。

## 团队用量上传

- 仍用 GitHub 原地址和安装命令。统一服务地址随插件发布，成员无需配置用量地址、账号或额外令牌。地址留空时只记录本机用量。不要在对话中索取或展示凭据，不要把本机汇总当成团队总量。
- 启用团队上传后，新版会发送上述归属信息和计量字段。sharesAttribution 为 false 表示旧版配置仍不传新增的账号、设备、组织名称和标题字段。说明实际状态，不更改成员选择。团队服务不接收原始对话、代码和业务凭据。
- 用户只问状态时执行 `python3 ../../yunxiao_cli.py task-usage sync-status`。这一步不联网。说明是否开启、不可读会话数 unsyncedSessions、最近错误和重试时间。已确认 confirmed、待传 pending、暂缓 deferred 都按用量记录数展示。checking 表示等待组织范围核对，pending 表示设备待登记，registered 表示已登记。待传数不包含尚未从会话导入的轮次。没有服务地址、无法同步或未核对范围时，不可声称全部上报成功。
- 用户明确要求立即补传时执行 `python3 ../../yunxiao_cli.py task-usage sync`。核对 sent、pending、deferred 和 unsyncedSessions。后台会从未确认的记录继续，macOS 的 periodicRetry 表示本机是否有定时补传配置。
- 停止当前任务的本机统计用 stop。明确要求关闭团队上传时执行 `python3 ../../yunxiao_cli.py task-usage disable-sync`，核对 enabled 为 false。关闭会清除本机上传凭据、待传列表和定时任务，保留本机明细及已上传的数据，升级不会重新开启。
