# DevAssist 团队用量接收服务

成员沿用 [GitHub 安装流程](https://github.com/dingquanxun/DevAssist)。用量服务独立部署，负责核对组织、登记设备、接收用量和对账。安装和更新插件不依赖这台服务器，也不要求成员提供用量令牌。

## 一、部署接收服务

在可信内网主机上进入 DevAssist 仓库根目录，或直接解压接收服务包，进入 DevAssist-usage-server 目录。示例采用 Python 3.9 及以上版本，服务端 SQLite 数据库保存在持久磁盘。请用服务账号专属的目录，限制访问，按团队要求备份。

本机联调可用以下命令。服务只监听回环地址，按 Ctrl+C 停止。

```bash
export DEVASSIST_USAGE_DB="$HOME/.local/share/devassist-team/usage.sqlite3"
python3 usage_server.py --db "$DEVASSIST_USAGE_DB" serve --port 8765
```

在 Linux 主机上可用 WSGI 服务运行。下面以 Gunicorn 为例。

```bash
export DEVASSIST_USAGE_DB="$HOME/.local/share/devassist-team/usage.sqlite3"
python3 -m venv "$HOME/.local/share/devassist-team/venv"
"$HOME/.local/share/devassist-team/venv/bin/python" -m pip install gunicorn
"$HOME/.local/share/devassist-team/venv/bin/gunicorn" --workers 2 --bind 127.0.0.1:8765 'usage_server:create_app()'
```

将工作目录、环境变量和启动命令交给现有服务管理工具。内网 HTTPS 网关直连上述端口。若外部根地址带路径前缀，转发时去掉该前缀。客户端不跟随跳转。保留 Authorization 请求头，不记录请求头或请求体。

- `GET /v1/scopes` 供客户端获取已开放范围的摘要。客户端在本机匹配，不在此步骤提交本人的组织、身份、用量或业务凭据。
- `POST /v1/enroll` 登记独立设备凭据。**仅允许可信团队网络访问。** 能访问注册入口并知道已开放范围的客户端可以申请名额。设备代号仅区分来源，不能核实员工身份。无法限制注册入口时，请保持自动注册关闭。
- `POST /v1/turns` 按批接收轮次。`POST /v1/receipts` 只核对当前凭据所属范围和设备的轮次标识。
- `GET /v1/account` 兼容原有个人上报账号。下载或安装插件无需访问这些接口。

**分发 0.14.0 或更高版本插件前，请先更新接收端。** 接收端需包含 `yunxiao_core/usage_totals.py`。接收端使用原有数据库，兼容原有事件和新事件。旧版接收端会拒绝新增字段，客户端保留未确认记录。旧版已配置的接收地址在重新确认前仍不新增账号、设备、组织名称和标题字段。手动配置的成员可在自己的终端运行 `python3 scripts/configure_token.py --service usage`，核对地址和新增字段后重新确认。确认前已开始的轮次和已入队的记录保留当时的归属字段，补传时也遵守这一规则。

## 二、统一启用

设备注册默认关闭。管理员从已经核对过的本机工作项统计中确认 `workitem.scope`，一般是 `org:组织ID`，独立实例为 `region:实例主机名`。下面的 org:demo 和 50 是示例，执行前替换为实际范围和设备上限。使用部署时的同一个数据库文件。

```bash
python3 usage_server.py --db "$DEVASSIST_USAGE_DB" enrollment --scope org:demo --limit 50
```

维护者只需要在 DevAssist 插件源码的 `yunxiao_core/usage_service.py` 中设置一次 `SERVICE_URL`，填入统一 HTTPS 根地址，再按原有流程验证并发布。当前值为空字符串，不自动登记、上传或安装定时任务。不要把设备令牌放进仓库。单独配置的历史个人账号保持原设置。

成员仍然只把原来的 GitHub 地址交给 Codex 安装。安装程序不连接用量服务，首次正式开工才核对范围。范围相符后，插件在系统凭据库中保存随机生成的设备凭据，首次发送前自动登记。服务不可用时先保留本机记录，恢复后再次核对。只补传符合范围且从该次关联开始的记录，不补发启用前的历史。已关闭上传的成员升级后仍保持关闭。

## 三、断点续传和对账

1. 从本机 Codex 会话增量读取已结束的轮次。读取位置、轮次明细和已启用范围的待传记录在同一事务中保存。尚未写完的日志行留到下次读取。
2. 每条用量有固定去重标识。每批最多 50 条、256 KiB。接收端按组织和去重标识写入，在提交事务后才返回确认。客户端核对完整回执，把已确认轮次和队列移除操作一起提交。进程中断后只重试未确认的批次。响应丢失时重复发送相同内容，服务端只记一次。
3. 发送失败后首次等待 1 分钟，之后按 2、4、8 分钟递增，最长 1 小时。到期后的下次同步再尝试。字段错误或内容冲突会拆批定位到具体轮次，保留异常记录，一小时后重试，其他正常轮次可以继续。
4. 补传时从本机明细修复待传列表。对已确认至少 24 小时的记录，按最早核对时间分批抽取，每次最多 50 条。服务端缺失的记录重新排队。恢复旧备份后，请同时检查设备授权记录。未恢复授权时需先处理认证错误。服务端删除记录后仍有可能被本机补回，执行有意的数据清理前先关闭对应设备上报。
5. 信任 Codex 事件脚本后可以按轮同步。开工、切换和收尾时也会在后台补传。macOS 桌面端在已配置服务且进入登记流程后，使用当前用户的 LaunchAgent 每分钟检查一次。用户已登录且系统允许后台任务时，退出 Codex 后仍可继续。定时任务使用已安装的插件路径，不保存令牌。未允许后台任务或在其他平台时，依赖后续工作流、事件脚本或手动补传。

设备关机或离线时无法立即上传。若本机日志在导入前被删除，或未确认的本机数据丢失，就无法凭空恢复。缺失的模型、用时或 Token 保留为空，不能据此认定没有消耗。

## 四、核对状态

成员可以直接说“查看团队用量上传状态”或“现在补传用量”。在仓库根目录也可以执行以下命令。第一条只读本机，第二条会联网。

```bash
python3 yunxiao_cli.py task-usage sync-status
python3 yunxiao_cli.py task-usage sync
```

- `registration` 的 checking、pending、registered 分别表示核对范围中、待登记、已登记。
- `sharesAttribution` 表示当前接收地址是否启用了新增字段，包括云效用户 ID、设备 ID、组织名称、工作项标题。旧记录不会补写身份。
- `confirmed` 是已确认记录数，`pending` 是待传记录数，`deferred` 是其中暂缓的异常记录数。主对话、子会话和外部 Agent 都可能产生记录。未导入或仍在运行的轮次不计入待传数。
- `unsyncedSessions` 是无法补读的会话数，`lastError` 和 `nextRetryMs` 可用于检查最近失败，`lastAuditMs` 表示最近一批对账时间。时间戳为 Unix 毫秒。空值或 0 表示尚无对应记录。
- `periodicRetry` 表示是否存在 macOS 定时任务配置。若持续有积压，请核对系统后台权限、网络、域名证书、组织范围、注册名额和接收端状态。

管理员在服务端查看汇总和明细。

```bash
python3 usage_server.py --db "$DEVASSIST_USAGE_DB" report --scope org:demo
python3 usage_server.py --db "$DEVASSIST_USAGE_DB" report --scope org:demo --summary
python3 usage_server.py --db "$DEVASSIST_USAGE_DB" report --scope org:demo --by-user
python3 usage_server.py --db "$DEVASSIST_USAGE_DB" report --scope org:demo --details
```

- 默认按工作项内部 ID 汇总，显示编号、标题、组织名称和每个账号的 `byUser` 明细。`members` 统计不同云效用户 ID 的数量。无账号的旧记录和查询身份失败的轮次计入 `unattributedTurns`，保留在总量里。
- `--summary` 显示范围内全部工作项的已知 Token 总量和分组。每个工作项和每个账号也有同样的 `totalTokens`、`byAgent`、`byModel`、`byAgentModel`。三种分组独立核对总量，不能相加。模型不明或旧数据无法拆分时归到空模型。缺失用量和部分统计分别查看 `missingTokenRecords`、`partialTokenRecords`。
- `agentRecords` 统计子会话和外部工具的用量记录，可能包含多次模型请求。子调用继承发起时的工作项和账号，Token 计入合计，时长和轮次只累计主对话，避免重复计算等待时间。
- `--by-user` 在指定范围内按 `yunxiaoUserId` 汇总所有工作项的运行毫秒数、Token、轮次数和缺失计量数。`deviceIds` 列出来源设备。多台电脑使用同一账号只计一人，同一电脑使用不同账号分别统计。空账号单列为未关联。
- `--details` 查看每条记录的 `yunxiaoUserId`、`deviceId`、`organizationName`、工作项 ID、编号、标题、记录标识 `eventId`、父记录标识 `parentEventId`、开始时间、用时、Agent、模型、Token 细项和完成状态。两个标识均为哈希值。模型切换时的 `modelUsage` 必须与记录合计一致。`member` 仍用于服务鉴权、对账和撤销。`deviceId` 按本机安装和组织范围保存，升级时沿用已有自动登记代号。新安装的设备 ID 与服务登记代号可以不同。

正式关联时客户端通过云效现有登录身份读取工时登记人 ID。组织名优先取工作项信息，中心版缺失时再按组织 ID 匹配组织列表。查询失败留空。用户 ID 和名称由客户端报告，服务端只验证上报凭据。原始会话和轮次 ID、对话正文、代码以及业务凭据留在本机。并行任务分别累计，耗时不自动写入云效人工工时。

## 五、停止或撤销

成员说“关闭团队用量上传”或执行 `python3 yunxiao_cli.py task-usage disable-sync` 后，清除上传凭据、待传列表、回执及定时任务。保留本机统计和已经上传的数据。

管理员将限额设为 0 可以停止新注册，原设备仍可上报。撤销某台设备时，用明细中的 `member` 替换示例值。若要限制该设备再次注册，请同时收紧网关访问权限。

```bash
python3 usage_server.py --db "$DEVASSIST_USAGE_DB" enrollment --scope org:demo --limit 0
python3 usage_server.py --db "$DEVASSIST_USAGE_DB" revoke --scope org:demo --member device-0123456789abcdef01234567
```
