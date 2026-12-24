<img src="adapters/codex/assets/logo.png" width="88" height="88" alt="DevAssist">

# DevAssist

**Codex 里的本地开发工作流**

在本地项目里给 Codex 一条云效工作项链接，先查清楚这次要改什么、怎么验收、合到哪条分支。写完代码，再对照 GitLab 的合入提交和 Jenkins 的构建记录，确定测试环境该验哪一版。

[下载分享 PPT](docs/workshop/DevAssist.pptx?raw=1) · [下载团队练习包](docs/workshop/DevAssist-workshop.zip?raw=1) · [让 Codex 安装](#让-codex-安装)

练习包解压后打开 `开始使用.html`，可以复制安装提示词，也可以跟着 DEV-27「判断能否合入」练一次提测和发布。离线演练只需要 Python 3.9+ 和 Git 2.38+，不需要 Token。运行 `python3 demo.py --step` 时，脚本在临时仓库里操作，UAT 和生产部署使用模拟记录。

## 一条需求怎么走到上线

1. **需求评审通过后**，创建技术需求并关联原业务需求。拆成可验收的工作项，排进迭代，登记各应用的测试分支。
2. 在对应仓库的 `feat` 分支上**开发和自测**，补上回归测试。合入前检查功能分支和迭代测试分支是否落后于主干，有没有冲突或多带的提交。
3. **提测前**，用本机 Git 将通过检查的功能分支合入本轮 `test` 并推送。提测需要目标测试分支的写权限，无需 MR。从 `test` 部署到 UAT，核对提交、构建号和部署记录，再交给测试同事验收。
4. **UAT 验收通过后**，从验收的那次提交拉出 `prod` 分支，从 `prod` 部署到生产。生产部署和线上验收都确认后，从 `prod` 向主干（`master` 或 `main`）发起 GitLab MR，团队评审后合入。

DevAssist 使用本机的 `aliyun devops` 和 Git，能查询 GitLab 和 Jenkins，也能按授权发起生产分支 MR。合入、推送和部署按项目的授权和发布流程执行。 [云效 CLI 文档](https://help.aliyun.com/zh/yunxiao/developer-reference/) · [GitLab CLI 文档](https://docs.gitlab.com/cli/)

[让 Codex 安装](#让-codex-安装) · [在 Codex 中使用](#在-codex-中使用) · [安装与连接](#安装与连接) · [从终端调用](#从终端调用) · [项目结构](#项目结构)

## 让 Codex 安装

打开 Codex 桌面端，新建一个本地对话。把下面四行一起复制过去。安装时不用提供 Token，也不用先下载业务仓库。

```text
https://github.com/dingquanxun/DevAssist
请在 Codex 桌面端安装 DevAssist。已有本地副本时，先核对来源再更新。
检查并补齐依赖，运行 python3 scripts/install.py，确认已启用。
把统一配置命令发给我。Token 我自己在本机填，别在对话里索取或显示。
```

看到 `devassist@devassist-local` 已启用，先留着 Codex 返回的配置命令。遇到授权提示时，先核对来源和要执行的命令。

**0.16.0 起支持[检查和确认更新](#检查和确认更新)。** 需要[排查环境问题](#排查-uat-和生产环境的问题)时，生产优先查 Elasticsearch，UAT 优先分析集群管理页下载的日志。离线分析无需配置服务账号或安装 kubectl。

**安装时不会上传用量。** 沿用已登录的云效账号，正式开工或手动关联任务后才开始统计。安装脚本会提示本机记录哪些信息，以及这个版本是否配置了统一上报地址。升级会保留原有上传设置。想确认本机实际状态，可在 Codex 里说「只查团队上传状态，不补传」。[查看用量与上传设置](#团队用量怎么上报)

### 检查和确认更新

安装一次后，在 Codex 对话中直接说下面的话。用 `$devassist:update` 可以明确指定[更新技能](skills/update/SKILL.md)。

| 你可以说 | DevAssist 会做什么 |
| --- | --- |
| 「检查 DevAssist 有没有新版本」 | 立即核对已安装版本和 GitHub 发布版本，显示目标提交。 |
| 「查看 DevAssist 更新内容」 | 列出待升级版本的[更新说明](skills/update/references/releases.md)。已是最新版时展示当前版本说明。 |
| 「确认升级 DevAssist」 | 核对之前展示的版本和提交，自动下载、安装并验证。生效后新开一个对话使用。 |

**每天提醒一次。** 在 Codex 核对并信任[更新脚本](hooks/update.py)后，每个本地自然日首次在 Codex 发消息时，插件会在后台检查 GitHub，多个对话共用一次检查。有新版才提醒。忽略提醒或说「稍后」即可继续手头的工作。检查不读取提示词或业务日志，不上传用量、业务凭据或工作目录。用量统计与更新检查可分别启用。未信任更新脚本时，已安装插件会在当天首次执行查工作项、开工、查构建等常规在线命令时检查，提醒写入标准错误流。断网时保留当前版本，当天仍可手动重查。

**确认范围只覆盖这次展示的提交。** 插件根据 Codex 注册的本地市场定位 DevAssist，保留业务仓库、个人凭据、配置和本机用量。源码安装只在官方仓库的干净发布分支上快进。工作区有改动、版本已变化或分支分叉时暂停。练习包安装只替换生成的插件，保留演练资料。安装或校验失败时会尝试恢复并验证旧版。若提示恢复未完成，保留现场，先检查本地安装。

也可以在 DevAssist 源码目录执行。前两条只检查，第三条查看更新说明。最后一条仅在确认升级后运行，把 `$sha` 设为检查结果中的完整 `targetCommit`。

```bash
python3 scripts/install.py --check
python3 scripts/install.py --check-update
python3 yunxiao_cli.py update changes
python3 scripts/install.py --update "$sha"
```

**从 0.15.0 或更早版本升级**，先让 Codex 按上面的安装提示更新一次。旧版没有每日检查脚本。首次升级完成后，在新对话中使用更新技能，按 Codex 的[事件脚本提示](https://learn.chatgpt.com/docs/hooks)核对信任状态。

### 已经能推代码，还要重新配 Git 吗？

原来用 SSH 或 HTTPS 都可以继续用。安装脚本不会替你生成密钥、修改 Git 配置或试推代码。用 HTTPS 的同事可以跳过 SSH 检查。

想检查 SSH，在同一个对话里按需选一句。把示例域名或目录换成自己的。

- **还没有仓库**　「公司的 GitLab 是 `git.example.com`，帮我检查它能不能认出我的 SSH 身份，不要改配置。」
- **已经保存企业域名**　「用 DevAssist 保存的 GitLab 域名检查 SSH 身份，不要推代码。」
- **手头已有项目**　「检查 `~/projects/orders` 里的提交身份和远端读取权限，不要推代码。」

身份验证通过，只说明 GitLab 认识你。指定项目目录才能检查这个仓库能否读取。能否推送还取决于项目和分支权限。第一次连接或没有密钥时，按[企业 GitLab 连接步骤](#连接企业-gitlab)操作。

### 提测需要测试分支的写权限

提测时，先把 `feat` 合到本地的本轮 `test`，再把合入提交推到远端 `test`。**能推自己的功能分支，并不能证明能推测试分支**。安装时的身份和读取检查不会试推。预检结果为 `ready` 也不代表已拿到推送权限。

- **用 SSH 推送**时沿用现有密钥。确认对应的 GitLab 账号有项目写权限。如果本轮 `test` 受保护，请管理员核对该分支的 [Allowed to push and merge](https://docs.gitlab.com/user/project/repository/branches/protected/)。仅允许合并 MR 的权限不够。
- **用 HTTPS 推送**时沿用本机 Git 凭据。如果用传统个人令牌做 Git 认证，推送需要能写仓库的权限，例如 [`write_repository`](https://docs.gitlab.com/security/tokens/access_token_scopes/)。分支保护规则同样生效。
- **DevAssist 查询 MR** 使用的 `read_api` 不能用于推送代码。生产发布和验收通过后，如需用插件发起 MR，传统令牌才需要 `api`。给 API 令牌增加权限不会解除分支保护。

推送失败时先核对账号、远端分支和保护规则。不要强推。推送成功后回读远端合入提交号，再核对 UAT 构建和部署记录。

### 在本机配置一次账号

暂停屏幕共享，打开自己的终端，粘贴 Codex 给出的 [`configure_token.py`](scripts/configure_token.py) **完整命令**。每个人的安装路径可能不同。配置脚本随插件安装，日常使用无需练习包。输入令牌时屏幕不会显示字符。

1. 脚本会显示 `1 云效`、`2 GitLab`、`3 Jenkins` 的保存状态。**直接回车只补齐未保存的账号**。只用其中几项可以输入序号，例如输入 `2 3` 只配 GitLab 和 Jenkins，原来的云效账号保持不变。
2. 按提示分别填写[云效](#连接云效)、[GitLab](#连接企业-gitlab)、[Jenkins](#连接-jenkins) 的个人令牌。每项独立验证并保存。验证失败不会替换旧令牌，也不影响已成功的服务。
3. 关掉终端，直接从桌面打开 Codex，在自己的项目里新开对话。用真实链接替换占位内容，试查一条已授权的记录。

```text
只读查看〈子任务链接〉，这个任务怎么验收？合到哪个测试分支？
帮我查一下〈MR 链接〉从哪个分支合到哪里，现在合进去了吗？
只读查看〈Jenkins 任务链接〉，最近一次构建成功了吗？给我构建号和链接。
```

**换 Token 时只选要更新的那一项**。在 DevAssist 仓库或解压的正式安装包根目录可直接运行以下命令。也可把对应参数加在安装脚本输出的完整命令末尾。

```bash
python3 scripts/configure_token.py
python3 scripts/configure_token.py --status
python3 scripts/configure_token.py --service gitlab
python3 scripts/configure_token.py --service jenkins
python3 scripts/configure_token.py --service yunxiao
```

`--status` 只检查本机保存标记，不读令牌、不联网。给单项命令加 `--clear` 可移除该项登录。例如 `--service jenkins --clear` 只删除本机 Jenkins 账号。兼容旧用法，单用 `--clear` 只删除云效账号。撤销令牌要回各自的平台操作。

三项账号分别保存在当前用户的系统凭据库。macOS 用钥匙串，Windows 用凭据管理器，Linux 需要桌面 Secret Service 和 `/usr/bin/secret-tool`。首次访问可能需要系统授权。换电脑或系统用户后需重新配置。

**已经装过旧版的同事**可以沿用原来的本地目录。确认 `origin` 指向 `dingquanxun/yunxiao-plugin` 后，可以运行 `git remote set-url origin https://github.com/dingquanxun/DevAssist.git` 更新地址。拉取更新后，在原目录运行 `python3 scripts/install.py`。脚本先安装并验证 `devassist@devassist-local`，再移除同一目录的旧插件和旧市场注册。其他目录的插件源保持原样。

在 Codex 新开对话，粘贴工作项链接就可以试查。以前保存的提示词只需要把冒号前的技能前缀换成 `$devassist`，冒号后的技能名不变。已保存的有效 Token、组织、团队配置和环境变量继续使用。

<details>
<summary>安装脚本的行为、依赖和排查方法</summary>

- 由 Codex 准备 Git 和 Python 3.9+。新安装可放在 `~/.local/share/DevAssist`。若之前装过 DevAssist 或原云效插件，先用 `codex plugin marketplace list --json` 核对原目录和仓库来源。需要更新时，仅对来源一致、工作区干净的默认分支执行 `git pull --ff-only`。不要覆盖另一个同名源。
- 在仓库根目录执行 [`python3 scripts/install.py`](scripts/install.py)。脚本检查 Git 2.38+、Codex CLI、阿里云 CLI 和云效扩展，按需用本机已有的 Homebrew、npm 或 `aliyun plugin install` 补装。脚本通过 `codex plugin` 注册本地插件源、安装插件和核对启用状态。如果 PATH 里已有可用的 `codex`，会直接复用。日常使用仍在桌面端进行。Windows 有 Python 启动器时可用 `py -3 scripts/install.py`。
- 缺少适用的包管理器时，请 Codex 根据操作系统按[安装说明](#安装与连接)补齐缺项，确认 PATH 生效后重跑。从旧市场迁移时，如果 Python 3.9 或 3.10 提示缺少 TOML 解析器，改用 Python 3.11+ 或安装 `tomli` 再运行。若旧市场还有其他插件或自定义设置，脚本会保留原配置并提示核对。
- 脚本构建插件、注册本地源，并核对启用状态、版本和实际安装内容。重复运行会跳过已通过的步骤。`--check` 只检查。`--with-gitlab` 可额外准备 `glab`，使用 GitLab 桌面账号查询 MR 时可以省略。
- 安装和离线检查不会读取凭据库。请本人在本机运行配置命令，不在参数、聊天、仓库或 Codex 配置文件中填写 Token。云效账号与配置时的阿里云 CLI 路径一起保存。插件只向对应云效 CLI 进程传入云效 Token。更换 CLI 安装位置时也要重新配置。
- 已保存的桌面账号优先。桌面账号不可读时请解锁凭据库或重新配置。未配置桌面账号时，仍可使用原有环境变量方式。安装和使用需在同一系统和用户下进行，WSL 与原生 Windows 凭据环境不同。
- 用自己的链接试查一条工作项。账号验证成功后，具体项目的访问仍取决于个人权限。

</details>

## 在 Codex 中使用

在插件市场 `devassist-local` 启用 DevAssist 后，在本地项目里新开一个 Codex 对话。复制下表的请求，把尖括号内的内容换成实际值。优先粘贴云效分享链接，涉及多个项目时把来源项目或项目集一起说明。

| 要做什么 | 可复制到 Codex 的请求 |
| --- | --- |
| 查工作项研发链路 | `$devassist:yunxiao-workflow 查 <工作项链接> 的关联需求、子任务、迭代、工时、最新评论和 GitLab MR。` |
| 承接业务需求 | `$devassist:requirement-intake 根据 <业务需求链接>，在 <研发项目> 创建一条技术类需求，并关联原业务需求。` |
| 拆任务和估时 | `$devassist:task-breakdown 根据 <技术需求链接> 拆分子任务，先给出各任务的验收点、负责人和预计工时草稿。` |
| 补登记 test 分支 | `$devassist:sprint-setup 给 <迭代链接> 的 API 补登记 test 分支 <GitLab 分支链接>。` |
| 排入迭代 | `$devassist:sprint-planning 把 <工作项链接> 排入 <迭代链接>，计划开始 <开始日期>，计划完成 <结束日期>。` |
| 生成开工任务 | `$devassist:agent-start 为 <工作项分享链接> 生成开工任务，涉及 API、Web。` |
| 按账号查用量 | `$devassist:task-usage 按组织和云效账号汇总本机的 Codex 运行时长和 Token，列出设备 ID，未关联的轮次单列。` |
| 查多 Agent 用量 | `$devassist:task-usage 这个工作项一共用了多少 Token？按 Agent、模型和两者组合分别列出，标明缺失数据。` |
| 核对上传状态 | `$devassist:task-usage 只查团队上传状态，不补传。是否上传云效用户 ID 和工作项标题？还有几条记录未确认？` |
| 合入前检查 | `$devassist:gitlab 只读检查 <仓库目录> 中的 <功能分支> 合入 <迭代链接> 登记的 API 测试分支，列出落后 main 的提交、额外变更和冲突。` |
| 收尾并录入工时 | `$devassist:sprint-closeout 在 <迭代链接> 中将 <任务编号> 设为已完成，实际工时填写 5.5 小时。` |
| 查评论或发布进展 | `$devassist:task-comments 给 <工作项链接> 发布评论「联调已通过，待测试环境回归」。` |
| 查 GitLab 合并请求 | `$devassist:gitlab 核对 <GitLab MR 链接> 的状态、源分支和目标分支。` |
| 查 Jenkins 构建 | `$devassist:yunxiao-workflow 查 <迭代链接> 里 Web 的 test 分支及最新匹配的 Jenkins 构建，Job 是 <Jenkins Job 链接>。` |
| 排查测试或生产故障 | `$devassist:troubleshoot UAT 的 API 在北京时间 <日期和时间> 返回 504。用集群管理页下载的 <日志文件> 和 <Langfuse trace 链接> 查失败环节，对照实际部署的代码。` |

需要排查 Flow 时，可以用 `$devassist:yunxiao-workflow` 查询指定流水线的运行记录和失败日志。

产品需求来自业务需求池，技术需求在研发项目承接时关联原需求。拆分后可以继续要求把草稿写成子任务，再安排排期。跨项目汇总按实际迭代 ID 查工作项，工时字段和完成状态按各工作项所在项目的配置处理。收尾缺少实际工时的任务会列为待补。

### 排查 UAT 和生产环境的问题

说清楚环境、应用、现象和发生时间。手里有请求 ID、trace、Pod 名或日志文件，直接带上。DevAssist 只读排查，按时间列出异常、状态码、耗时和证据位置。有实际运行版本时，再对照对应提交的代码。

- **UAT**　「今天北京时间 9 点订单接口超时。去 UAT 集群管理页下载 API 的容器日志，按请求 ID 查一下。Pod 重启过，也看一下上一个容器。」
- **生产**　「生产的请求 `req-example` 返回 504。查 12 月 22 日北京时间 9 点前后五分钟的 Elasticsearch 日志，找到关联 trace 后核对 Langfuse，看看时间花在哪里。」

**有下载文件就可以离线查**。把集群日志、Kibana CSV 或 Langfuse trace JSON 的本地路径交给 Codex。下面两条命令分别按请求 ID 找到 trace，再用日志里实际出现的 trace ID 串起两个文件。

```bash
python3 yunxiao_cli.py troubleshoot --env uat --log pod.log.gz --request-id req-example
python3 yunxiao_cli.py troubleshoot --env uat --log pod.log.gz --log trace.json --trace-id trace-example
```

**生产默认先查 Elasticsearch（ES）**。给出时间段和请求 ID 或应用名即可。没有 ES API 权限时，可通过已授权的 Kibana Discover 查看生产日志。按需用 Langfuse 补查链路，或从已登录的 Kubernetes Dashboard 下载容器日志。UAT 优先使用管理页下载物。两种环境都无需集群直连权限，已有直连权限时可选用 `kubectl logs`。

按[环境与账号配置](skills/troubleshoot/references/sources.md)登记入口，用 `--sources` 查看本环境配置。每次在线查询限定一个环境和一段带时区的时间，最长 24 小时。明确指定 `--log`、`--pod` 或 `--langfuse` 时只查指定来源，需要同时查 ES 再加 `--es`。

```bash
python3 yunxiao_cli.py troubleshoot --env production --sources
python3 yunxiao_cli.py troubleshoot --env production --request-id req-example \
  --start 2026-12-22T08:55:00+08:00 --end 2026-12-22T09:05:00+08:00
```

若报告显示 `partial`，请看各来源的错误或跳过数量。文件缺少环境标签时，先核对下载来源。只看到构建成功、某次超时或日志断流时，仍需继续核实实际版本和具体原因。[查看排查技能](skills/troubleshoot/SKILL.md)

### 登记迭代的 test 分支

新建迭代时提供项目、名称、起止日期和负责人，分支可以一起登记。本轮目标可以一并写进迭代描述。

```text
$devassist:sprint-setup 在 <研发项目> 创建 <迭代名>，起止日期为 <开始日期> 到 <结束日期>，负责人是 <负责人>。API 的 test 分支为 <GitLab 分支链接>。
```

给已有迭代补登记时，提供迭代链接和各应用的分支链接。也可以分别提供应用名、完整仓库链接和分支名。插件先核对远端分支。补登记提交原迭代名称和新描述，并按毫秒值核对读回的起止时间，同时核对负责人。

分支表保存在云效迭代概览的描述中，每个应用登记一行。

| 应用 | 仓库 | 分支名 |
| --- | --- | --- |
| API | `https://gitlab.example.com/example-team/api` | `test-example` |

云效命令行接口的描述上限是 **100 字符**，按整段描述计算。超过上限时，插件会给出网页链接和可复制的完整描述。补登记时在目标迭代的概览中保存描述，新建时在项目的迭代页使用准备好的描述。 [迭代登记技能](skills/sprint-setup/SKILL.md)

### 把开工任务交给 Coding Agent

用工作项编号或分享链接生成参考说明。子任务正文为空时，插件会列出直接父项及能提取到的验收依据。父项说明只供核对本次范围。

需要派工时，明确说明允许开发、自测、合入中的哪些操作，并给出迭代中登记的应用名。已完成或归档的工作项和已归档迭代仅生成参考说明。 [开工任务技能](skills/agent-start/SKILL.md)

授权合入时，`agent-start` 自动对照迭代分支表执行[合入前置检查](#合入前置检查)。工作刚开始、功能分支尚未就绪时，可以先派发开发和自测。每次实际合入前应按最新分支头重查。

### 这个任务花了多久，用了多少 Token？

在 Codex 桌面端打开业务项目，给出云效工作项链接。授权开发、自测或合入并通过开工检查后，DevAssist 会把当前对话关联到这个工作项。只查需求或生成参考说明不会自动开始统计。

- **开始**　「从这一轮开始，把这个对话的用量记到〈云效工作项链接〉。」
- **查看**　「这个任务用了多久、多少 Token、哪些模型？把每轮明细列给我。」
- **切换**　「现在开始做〈另一个工作项链接〉，这轮开始记到新任务。」
- **结束**　「这轮做完就停止统计。」如果单独发一条“停止统计”，这条控制消息不计入任务。

同一工作项在多个对话中的记录按云效组织或实例和工作项内部 ID 汇总，保留编号、标题和每轮的开始结束时间、用时、模型、Token 和完成状态。并行对话各自累计。一个对话同时只关联一个工作项，切换时整轮归新任务。由主对话派生的 Codex 子会话沿用发起时的关联。单独打开的其他对话需要重新关联。在已关联的对话里聊其他事情前，请先停止统计。

正式开工或切换任务时，插件用登记云效工时的同一身份查询当前用户 ID，同时记录组织名称、设备 ID、工作项编号和标题。换云效账号后请重新关联任务。每轮保留关联时的信息，补传和改名不会改变历史归属。查不到账号时用量单列为“未关联”，不会按工作项负责人猜测。组织名称无法确认时留空。

**用时** 只累计主对话已结束的轮次，包含等待工具执行的时间，排除两轮之间的间隔。子会话和工具用时不再叠加。中断的轮次单独标明。插件不会自动回填云效工时。

**Token** 包含主对话、能核实来源的 Codex 子会话，以及 pi、Kimi 和 Antigravity（`agy`）返回的有效用量。调用时自动沿用当前工作项和账号。对话运行期间，已完成的子调用可能先计入。没有计量的记录标为未知，输出截断时标为部分统计。旧版已经结算的轮次不会追溯重算。

| 统计来源 | 采集方式 |
| --- | --- |
| Codex 和派生子会话 | 按各自会话累计值的增量计算。切换模型时按当时的模型记账。 |
| pi | 读取助手响应的用量。相同响应在单步和最终结果中只记一次。 |
| Kimi | 按本次调用的会话和时间范围读取逐请求用量，缺少日志时使用可核对的结构化输出。 |
| Antigravity（agy） | 使用本次调用的用量。恢复会话时优先取本次新增步骤，不重复累加历史总量。 |

已授权使用外部 Agent 时，开工流程会引导 Codex 用 [task-usage run](skills/task-usage/SKILL.md#调用其他-agent) 调用，无需再传工作项编号。它会补齐 JSON 输出选项，保留当前工作目录。外部工具按需自行安装和登录。直接执行的简单命令如果留下结构化用量或明确的会话标识，也可从 Codex 的执行记录补读。独立终端、复杂脚本及没有可核对记录的调用可能漏计。插件不会根据输出字数估算 Token，也不会按时间猜测其他对话归属。

总数、按 Agent、按模型、按 Agent 和模型组合是同一批记录的四种查看方式。例如主对话用了 200 Token，pi 和 Kimi 分别用了 40 和 60，合计就是 300。若 pi 和 Kimi 共同使用另一款模型，该模型合计 100。不要把不同视图、缓存或推理细项再相加。

默认只记在当前用户的 `$CODEX_HOME/devassist/usage.sqlite3`，通常位于 `~/.codex/devassist/`。用量库只保存关联和计量所需的元数据，不保存提示词、回答、命令正文、代码或工具输出。会话格式变化、禁用历史记录或同步前删除会话，可能导致数据不完整。

DevAssist 自带 [Codex 事件脚本](https://learn.chatgpt.com/docs/hooks)。如需在每轮结束时自动记录，按 Codex 提示核对并信任插件中的 `hooks/usage.py`。未启用脚本时，查询、切换和停止统计都会从仍在本机的关联会话补齐已结束的轮次。启用脚本不会直接开启团队上传。

在目标 Codex 对话里执行 `start` 和 `stop`。从仓库根目录执行 `report --by-user` 可离线查看本机各组织、各账号的汇总。需要合并同一账号在多台电脑上的用量时，由管理员查[服务端报表](docs/usage-server.md#四核对状态)。

```bash
python3 yunxiao_cli.py task-usage start "$workitem_url"
python3 yunxiao_cli.py task-usage status
python3 yunxiao_cli.py task-usage report
python3 yunxiao_cli.py task-usage report --summary
python3 yunxiao_cli.py task-usage report --by-user
python3 yunxiao_cli.py task-usage report "$workitem_number" --details
python3 yunxiao_cli.py task-usage stop
```

`report --summary` 展示已知总量 `totalTokens` 和三个分组 `byAgent`、`byModel`、`byAgentModel`。加工作项编号可限定范围。请同时核对未知记录数 `missingTokenRecords` 和部分统计数 `partialTokenRecords`。

开工时可用 `agent-start --no-track` 跳过自动关联，已有任务请先停止。执行最后一轮开发时可用 `task-usage stop --after-turn` 把这一轮算完再停。[查看统计说明](skills/task-usage/SKILL.md)

### 团队用量怎么上报？

每个人照旧用 [GitHub 仓库地址](https://github.com/dingquanxun/DevAssist) 让 Codex 安装，命令仍是 `python3 scripts/install.py`。安装时不用填用量地址、申请额外令牌或下载另一份安装包。云效、GitLab、Jenkins 的账号配置沿用原有流程。

当前 [usage_service.py](yunxiao_core/usage_service.py) 的 `SERVICE_URL` 留空，新安装默认只在本机统计。已有手动上传设置继续生效。团队启用或升级时，管理员先按[接收服务说明](docs/usage-server.md)部署新版接收端、开放组织范围，再由维护者设置统一 HTTPS 地址并分发插件。首次正式开工时插件核对范围，符合条件才生成独立设备凭据。

每条用量在本机写入时，同一事务会保存明细和待传任务。服务端入库确认后才移除待传记录。断网或中途退出后从未确认的记录续传，重复请求不会重复累计。自动上报启用后，macOS 还会在当前用户已登录时定时补传和对账，关闭 Codex 后也能恢复。其他系统随工作流和已信任的事件脚本重试。

上报字段包括组织或实例范围、组织名称、云效用户 ID、设备 ID、工作项 ID、编号和标题、用量去重标识、父轮次的哈希标识、起始时间、用时、Token、Agent、模型及其用量和状态。同一组织内，同一云效账号在多台设备的用量合并统计。原始会话 ID、对话正文、代码和业务凭据留在本机。旧版手动配置的接收地址在重新确认前仍不上传新增账号、设备、组织名称和标题字段。接收端应先升级至支持多 Agent 记录的版本。

**升级后如何核对？** 在仓库根目录运行 `python3 scripts/install.py --check` 核对依赖、版本和启用状态。再运行 `python3 yunxiao_cli.py task-usage sync-status` 查看本机上传设置，查询不会联网或补传。

| 检查结果 | 含义 |
| --- | --- |
| `enabled` 为 `false` | 当前未启用上传。若 `registration` 为 `checking`，还在等待核对组织范围。 |
| `enabled` 为 `true` 且 `sharesAttribution` 为 `true` | 新轮次可携带账号、组织名称、设备 ID 和标题。查看 `confirmed` 和 `pending` 分别确认已收到和仍待传的用量记录数。 |
| `enabled` 为 `true` 且 `sharesAttribution` 为 `false` | 旧配置暂不上传账号、设备、组织名称和标题。原来手动配置的成员可在个人终端运行 `python3 scripts/configure_token.py --service usage` 重新确认。确认前开始或已入队的轮次沿用原归属字段。 |

想停止当前任务的统计，直接说「停止统计」。要关闭团队上传，请说「关闭团队用量上传」。后者会清除本机上传凭据、待传队列和定时任务，保留本机明细及已上传的数据。升级保留关闭选择。

### 查进行中的迭代与提测证据

```text
$devassist:yunxiao-workflow 查 <研发项目> 进行中的迭代。
```

插件按迭代状态 `DOING` 查询。接口筛选为空时会逐页检查完整列表。拿到迭代链接后，可以继续查询具体应用和工作项的合入情况。

```text
$devassist:yunxiao-workflow 核对 <迭代链接> 里 API 的 test 分支，给出 <工作项编号> 的合入提交。
```

报告附工作项链接、远端分支和匹配到的合入提交。查询会逐项读取指定范围内的评论，Git 未命中或暂不可用时也会读取。评论读取失败的工作项需单独核对。要登记已确认的构建号，可用 `$devassist:task-comments` 把下面的记录发布到对应工作项，后续查询会按应用和分支关联。

```text
测试环境构建 | API | <test 分支名> | <环境名> | <实际构建号>
```

配置 Jenkins Job 后，迭代查询会读取该 Job 最近 50 次构建，按迭代登记的应用仓库和 test 分支匹配 Git checkout。`jenkinsBuilds` 返回最新匹配的构建号、结果、链接及可确定的提交。`testEnvironmentBuilds` 来自工作项评论。判断环境是否已上线时还要核实部署和验收记录。

## 安装与连接

### 依赖与安装顺序

日常安装直接用[给 Codex 的四行提示词](#让-codex-安装)。如果要手动排查，按下面的顺序核对。

1. **安装插件**。准备 Git 2.38+ 和 Python 3.9+，运行 `python3 scripts/install.py`。脚本检查 Codex CLI、阿里云 CLI 和云效扩展，按需补装。插件显示已启用后，再单独验证要用的服务。
2. **检查 Git**。提测需要对目标测试分支的推送权限。本机提交要有 Git 姓名和邮箱。拉取、推送继续用已有 SSH 或 HTTPS 凭据。只查企业域名无需克隆项目，检查具体仓库时再给本地目录。
3. **配置服务**。在自己的终端运行一次 `configure_token.py`。云效用个人访问令牌，GitLab 用企业域名和个人令牌，Jenkins 用实例根地址、用户 ID 和个人 API Token。用桌面账号查 GitLab 不要求安装 `glab`。团队默认值可放在本地 JSON，用 `YUNXIAO_CONFIG_PATH` 指定位置。
4. **在桌面端验证**。关掉终端，在 Codex 新开对话，用自己有权访问的链接做一次只读查询。若失败，请它分别报告「依赖缺失」「账号未配置」或「项目权限不足」，只显示检查结果，别打印环境变量或凭据。

### 构建并安装插件

在项目根目录执行以下命令。构建需要 Python 3.9 或以上版本，命令行安装使用 Codex CLI。

```bash
python3 adapters/codex/build.py
python3 yunxiao_cli.py doctor --compare plugins/devassist
codex plugin marketplace add .
codex plugin add devassist@devassist-local
codex plugin list --marketplace devassist-local
```

日常升级用[检查和确认更新](#检查和确认更新)。本地开发调试时可重新构建，再运行 `codex plugin add devassist@devassist-local`。桌面端也可以在构建和注册后，选择 `devassist-local` 市场并安装 DevAssist。旧市场迁移请使用上面的安装脚本。[Codex 本地插件安装](https://developers.openai.com/plugins/build/plugins#how-local-marketplaces-work)

用 `python3 plugins/devassist/yunxiao_cli.py doctor --compare "$installed_plugin_dir"` 核对实际安装目录与本次构建。即使版本号相同，也要检查内容摘要和可用命令。诊断在本地完成，凭据已配置仍需通过实际的只读请求验证权限。

### 配置团队默认值

在 `~/.config/yunxiao-plugin/config.json` 中填写团队的 GitLab 主机和实际云效项目名称。也可以通过 `YUNXIAO_CONFIG_PATH` 指定另一份本地配置。用 `python3 yunxiao_cli.py config` 查看当前生效的值。

```json
{
  "gitlabHost": "gitlab.example.com",
  "businessProject": "产品需求池",
  "developmentProject": "项目研发"
}
```

三个字段均可省略。省略 `gitlabHost` 时优先使用桌面账号保存的主机，否则使用 `gitlab.com`。省略项目名称时，在请求中提供项目链接或名称。令牌通过本机凭据管理器或环境变量传入。

### 连接云效

安装阿里云 CLI 后，加载云效命令。已经能运行 `aliyun devops version` 时可直接配置凭据。 [阿里云 CLI 安装](https://help.aliyun.com/zh/cli/install-update-alibaba-cloud-cli)

```bash
aliyun plugin install --names aliyun-cli-devops
aliyun devops version
```

点云效工作台头像 → 个人设置 → 个人访问令牌 → [新建访问令牌](https://help.aliyun.com/zh/yunxiao/developer-reference/obtain-personal-access-token/)。按需勾选本人信息、组织列表、项目、工作项和迭代的读取权限。在[统一配置脚本](#让-codex-安装)里选 `1` 并粘贴 Token。中心版有多个组织时选一次，Region 版先核实实例接入地址。

仅在直接使用阿里云 CLI、配置 Region 实例地址或沿用旧环境时，按下表准备对应的变量。中心版使用个人访问令牌和组织 ID，Region 版使用个人访问令牌和实例的 API 接入地址。 [云效 CLI 配置](https://help.aliyun.com/zh/yunxiao/developer-reference/)

| 变量 | 用途 |
| --- | --- |
| `ALIBABA_CLOUD_YUNXIAO_ACCESS_TOKEN` | 云效个人访问令牌。 |
| `ALIBABA_CLOUD_YUNXIAO_ORGANIZATION_ID` | 中心版组织 ID，可在组织管理后台查看，也可用 `aliyun devops base-list-organizations` 查询。 |
| `ALIBABA_CLOUD_YUNXIAO_API_BASE_URL` | Region 版的 API 接入地址。 |

在插件根目录运行以下命令即可用已配置的账号核实本人信息。请勿将返回的个人信息发送到群聊。

```bash
python3 yunxiao_cli.py devops base-get-user-by-token
```

### 连接企业 GitLab

在 DevAssist 源码或配套安装包的根目录运行。下列命令**任选一条**，先把示例域名或目录换成实际值。加 `--check` 只复检，不安装或更新。安装时顺便检查可去掉 `--check`。

```bash
# 已有团队配置 gitlabHost 或已保存桌面账号，检查 SSH 身份
python3 scripts/install.py --check --check-ssh
# 还没有本地仓库，临时指定企业 GitLab 域名
python3 scripts/install.py --check --gitlab-host git.example.com
# 有本地仓库，检查 Git 提交身份，并尝试读取 origin
python3 scripts/install.py --check --checkout "$HOME/projects/orders"
```

前两条只验证 SSH 身份。指定域名不会保存它，也不会扫描其他仓库。第三条适用于 SSH 和 HTTPS，只读访问指定项目。三条都不试推。普通安装完成后，Git 检查失败可以稍后处理。用 `--check` 复检失败会返回非零状态。如果脚本的 `--help` 里没有这些选项，请使用带有相应参数的 DevAssist 源码或团队练习包。

**SSH 没连上时怎么处理**

1. 核对公司网络、VPN 和主机名。首次连接先向管理员核对主机指纹，再在个人终端执行 `ssh -T git@git.example.com`。仅在指纹一致时确认，指纹变化时先停下核实。
2. 已有密钥时，检查 SSH 代理和 GitLab 账号下登记的公钥。确认没有可用密钥再运行 `ssh-keygen -t ed25519 -C "工作邮箱"`，设置口令，选择未占用的文件名。不要覆盖现有文件。
3. 进入 GitLab 头像 → Edit profile → Access → SSH keys → Add new key。只粘贴以 `.pub` 结尾的**公钥文件内容**，私钥留在本机。保存后重新检查。[GitLab SSH 指南](https://docs.gitlab.com/user/ssh/)

平时用 HTTPS 的同事直接沿用 Git 凭据管理器。装好后也可以在业务项目里对 Codex 说「检查我能不能读当前仓库，不要推送」。

**GitLab API** 用于查 MR 和生产发布后的评审。查询用 `read_api`。需要通过 DevAssist 发起 MR 的同事，按照团队政策为传统个人令牌选择 `api` 并确保本人有项目权限。脚本只验证身份，不会自动给现有令牌增加权限。

1. 在企业 GitLab 点头像 → Edit profile → Access → Personal access tokens → Generate token。提示选择类型时选 Legacy token。填名称和到期日，按上面的用途选权限。暂停投屏后生成并复制。[个人令牌入口](https://docs.gitlab.com/user/profile/personal_access_tokens/) · [权限说明](https://docs.gitlab.com/security/tokens/access_token_scopes/)
2. 运行统一配置命令，选 `2`。输入域名，例如 `gitlab.example.com`。团队已设 `gitlabHost` 时先核对域名。确认后再粘贴个人令牌。脚本通过 HTTPS 调用 [GitLab 当前用户接口](https://docs.gitlab.com/api/users/)，验证通过后单独保存这对主机和令牌。
3. 在 Codex 中粘贴 MR 链接，请它只读核对源分支、目标分支和状态。也可以在仓库根目录运行以下命令。

```bash
python3 yunxiao_cli.py gitlab-mr --url "$mr_url"
python3 yunxiao_cli.py gitlab-mr --url "$mr_url" --diff
python3 yunxiao_cli.py gitlab-mr --repo "$repo_url" --reviewer-me
```

MR、分支和提交历史查询可直接使用桌面账号，无需额外安装 `glab`。未保存 GitLab 桌面账号时可继续使用既有的 [glab 登录](https://docs.gitlab.com/cli/auth/login/)。已保存的桌面账号权限不足时不会自动切换账号。只查云效可给 `workitem` 加 `--no-gitlab`。

### 连接 Jenkins

1. 先在浏览器确认自己能看目标 Job。点右上角用户名 → Security → API Token → Add new Token，填写名称后点 Generate。也可在实例根地址后加 `/me/security`，旧版入口可能叫 Configure。[获取个人 API Token](https://www.jenkins.io/doc/book/system-administration/authenticating-scripted-clients/)
2. 运行统一配置命令，选 `3`。按提示填实例 HTTPS 根地址、本人用户 ID 和 API Token。假如 Job 地址为 `https://ci.example.com/jenkins/job/web/`，根地址就是 `https://ci.example.com/jenkins`。脚本会通过 [WhoAmI](https://javadoc.jenkins.io/hudson/security/WhoAmI.html) 确认账号，未通过就不更新。
3. 从桌面打开 Codex，提供同一实例里的 Job 链接，请它只读核对最新构建。单项构建和迭代构建匹配都使用已保存的账号，结果仍取决于本人对该 Job 的读取权限。

如果希望按迭代中的应用名匹配构建，可以在已有的团队 `config.json` 里增加 `jenkinsJobs` 字段。只放不含密钥的 Job 链接，保留已有字段。例如 `"jenkinsJobs": {"Web":"https://ci.example.com/jenkins/job/web/"}`。也可以在请求里直接给出链接。`sprint-query detail` 的 `--jenkins-job 应用名 Job链接` 优先于环境变量 `JENKINS_JOBS`，后者优先于团队配置。多分支流水线可填写父 Job 链接。

没有保存 Jenkins 桌面账号时，继续支持 `JENKINS_URL`、`JENKINS_USER`、`JENKINS_API_TOKEN`。此前只在某个终端或旧练习示例里配置过的同事，改用桌面账号时请本人重新输入一次。插件不会自动导入其他工具的令牌。

## 从终端调用

从项目根目录运行。示例中的变量使用实际的云效 ID、分享链接或 GitLab 分支链接。也可以在其他工作目录用 `yunxiao_cli.py` 的绝对路径调用。

```bash
python3 yunxiao_cli.py --help

python3 yunxiao_cli.py workitem "$workitem_url"

python3 yunxiao_cli.py sprint-query list --project-id "$project_id" --status DOING

python3 yunxiao_cli.py sprint-query detail --project-id "$project_id" \
  --sprint-id "$sprint_id" --app 'API' --workitem "$workitem_number"

python3 yunxiao_cli.py sprint-query detail --project-id "$project_id" \
  --sprint-id "$sprint_id" --app 'Web' --jenkins-job 'Web' "$job_url"

python3 yunxiao_cli.py jenkins-build --job-url "$job_url" --number "$build_number"

python3 yunxiao_cli.py sprint-items --sprint-id "$sprint_id" \
  --project "$source_project_id" --project "$another_source_project_id"

python3 yunxiao_cli.py sprint-setup register --project-id "$project_id" \
  --sprint-id "$sprint_id" --branch 'API' "$api_branch_url"

python3 yunxiao_cli.py agent-start "$workitem_number"
python3 yunxiao_cli.py agent-start "$workitem_url" --app 'Web' --allow develop --allow test

python3 yunxiao_cli.py closeout "$workitem_number"
python3 yunxiao_cli.py sprint-items --sprint-id "$sprint_id" --project "$source_project_id" --effort
python3 yunxiao_cli.py effort "$workitem_number" --task-target 10 --personal-target 6 --date "$work_date" --description "$description"

python3 yunxiao_cli.py release --checkout "$checkout" --fix "$fix_sha" --build UAT "$uat_sha" --build production "$prod_sha"
python3 yunxiao_cli.py release --checkout "$checkout" --fix "$fix_sha" --evidence "$evidence_json"
```

`--project-id` 指迭代归属的项目。跨项目汇总时给 `sprint-items` 传多个来源 `--project`，也可以传 `--program` 按项目集汇总。查询提测证据时，`sprint-query detail` 支持 `--source-project`、`--program` 和指向本地仓库的 `--checkout`。查看新建迭代的参数可运行 `python3 yunxiao_cli.py sprint-setup create --help`。

### 合入前置检查

只读检查一个仓库时使用 `merge-check`。用迭代分支表中的 GitLab 路径和测试分支名。默认使用当前目录、当前分支及远端 `main`。

```bash
python3 yunxiao_cli.py merge-check --checkout "$checkout" --project group/api \
  --feature "$feature" --test "$test_branch"
```

已授权合入的派工可用下列命令。目标分支直接取自工作项所属迭代。省略 `--merge-check` 时自动匹配当前仓库和当前分支。多应用可重复指定 `--app` 和 `--merge-check`。

```bash
python3 yunxiao_cli.py agent-start "$workitem_number" --allow merge --app API \
  --merge-check API "$checkout" "$feature"
```

预检需要 Git 2.38+ 和读取 `origin` 的权限。它在临时仓库中使用 [git merge-tree](https://git-scm.com/docs/git-merge-tree/2.38.0) 模拟合并，保留工作区、索引和分支。仅检查已提交且推到远端的版本。本地同名功能分支与远端不同、远端缺分支、查询失败或预检期间分支变化时均暂停。该检查在插件内执行，不会安装 GitLab 服务端规则、推送分支或执行项目测试。

| 远端状态 | 预检结果与下一步 |
| --- | --- |
| 测试分支包含基线 | 无冲突且证据完整时为 `ready`。功能分支可以落后，需核对合并结果与测试证据。 |
| 只有测试分支落后 | `review`，核对将额外带入的主干提交，再按授权同步和复查。 |
| 两边均落后或出现冲突 | `blocked`，先核对基线同步或解决冲突，重新检查。 |
| 功能提交已在测试分支 | `already_merged`，避免重复合入。 |
| 无匹配仓库或无法核实 | 派工显示 `pending` 或 `unknown`，补齐条件后重查。 |

独立预检仅 `ready` 返回 0。派工请求合入时，任一应用未通过，命令仍输出任务说明，返回非零并暂停合入。其他已授权的开发、自测可以继续。检查通过不会增加授权。合入前对照三条分支 SHA，分支发生变化时重新预检。合入后回读目标提交并核对结果树。

- `heads` 记录三个远端 SHA，`behindMain`、`missingMain` 分别给出相对最新主干的落后数、缺少的提交与涉及文件。`incoming` 列出目标尚未包含的功能分支提交，`extraMain` 是其中来自主干的部分。`merge` 给出模拟结果树和变更文件，或冲突文件。两边都落后时，`baselineMerge` 另列同步基线到测试分支的模拟结果。
- 计数基于 Git 提交祖先关系。默认每组至多列出 50 条提交和 200 个文件，超出会标记截断。待合入变更或模拟结果的文件清单未列全时，用 `merge-check --full` 查看完整差异。派工也支持 `--full`，仍以摘要展示。完整模式保留基线和冲突检查。
- 其他主干用 `--main 分支名`。仅在迭代有明确基线约定时，才给 `merge-check` 传 `--baseline 完整SHA`，或给 `agent-start` 传 `--baseline API 完整SHA`。该提交须在远端主干历史上。`behindBaseline` 以约定提交为准，分支已包含超出约定范围的主干提交时，`beyondBaseline` 提示复核。

### 推送功能分支和合入测试分支

可以直接对 Codex 说「把 DEV-27「判断能否合入」的改动提交并推到功能分支。核对迭代登记和自测结果，预检通过后合入并推送本轮测试分支」。只要求提交时，Codex 只用本机 Git 提交本次改动，保留其他文件。下面是对应的交付命令。主干按实际仓库指定，所有 SHA 均使用完整值。

写入前按迭代登记核实应用、项目和分支。当前测试目标支持 `test`、`test-20261217`、`test/iteration-1` 等命名，生产来源支持 `prod`、`production`、`release` 及其分隔符或数字后缀。推送前会核对 `origin` 的有效读取和推送地址是否唯一且一致。

```bash
python3 yunxiao_cli.py git-deliver --checkout "$checkout" --project group/api \
  --feature "$feature" --test "$test_branch" --main "$main" --push-feature "$feature_sha"
python3 yunxiao_cli.py merge-check --checkout "$checkout" --project group/api \
  --feature "$feature" --test "$test_branch" --main "$main"
python3 yunxiao_cli.py git-deliver --checkout "$checkout" --project group/api \
  --feature "$feature" --test "$test_branch" --main "$main" \
  --merge-test "$feature_sha" "$test_sha" "$main_sha"
```

`git-deliver` 不带写入选项时只预检。推送功能分支时核对当前分支和提交。只有预检为 `ready`、测试证据和授权都已核对时才进行最后一步，沿用相同的 `--baseline` 和 `--full` 选项。工具在临时工作区合并，核对父提交和预检结果树，推送后回读远端。碰到冲突、分支变化、钩子拒绝或权限问题时停止，先核对远端状态。

### 生产验收后合回主干

使用与 `release` 相同的证据文件，按应用分别核对。生产环境填写 `production`、`prod`、`生产` 或 `生产环境`。最新生产记录须为成功构建、部署成功、已验收，且完整提交号与生产分支头一致。只有构建成功或 UAT 验收记录时不能发起 MR。

```bash
python3 yunxiao_cli.py release-mr --checkout "$checkout" --project group/api \
  --production "$prod_branch" --main "$main" --evidence "$evidence_json"
```

预览结果为 `ready` 且已获授权时，再给同一条命令加 `--apply "$source_sha" "$target_sha"`，使用结果中的 `sourceSha` 和 `targetSha`。已有同项目同分支的 MR 时复用链接，主干已包含该提交时返回 `already_merged`。新 MR 默认为草稿，团队在 GitLab 评审和合入。DevAssist 不代批、不自动合并、不直推主干。

### 收尾和发布核对

- `workitem` 展示首个需求、路径上的直接关联和子树。即使返回 `relationshipsComplete=true`，判断能否关闭父项仍要用 `closeout`。默认只预检。仅在明确授权后使用 `--apply <候选内部ID> --summary <总结>`。操作前重新检查全部候选，写后核对评论和状态。
- `effort` 默认对账或预览。任务目标和个人目标均为该项全周期累计小时数，个人只补差额。`--plan-hours` 单独设置预计工时，`--estimate-actual` 仅记录本次估算口径。授权后才加 `--apply`。详见[收尾与工时](skills/sprint-closeout/SKILL.md)。
- `sprint-query detail --merges all` 列出每个仓库最近 300 条提交内的全部匹配，`first` 和 `latest` 分别取首次和最近变更。只匹配合并说明时 `matchedChange` 为假。
- `release --build` 只查修复提交能否从构建提交回溯到。要核对环境，用 `--evidence` 提供同一仓库、各环境内构建号可比较的 JSON 数组。下面的合成示例中，第一次部署失败，第二次重试成功且已验收。缺少验收证据时为 `unknown`。

```json
[
  {"environment":"production","number":1,"commit":"abc12345","result":"FAILURE","deployment":"failed","verified":false,"url":"https://ci.example.org/job/web/1/"},
  {"environment":"production","number":2,"commit":"abc12345","result":"SUCCESS","deployment":"success","verified":true,"url":"https://ci.example.org/job/web/2/","verificationUrl":"https://example.org/checks/2"}
]
```

### 离线回归测试

```bash
python3 -B -m unittest discover -v
```

测试使用合成数据、模拟的 CLI 响应与临时 Git 仓库，无需云效凭据。

## 项目结构

Codex 加载技能，技能通过共享命令行调用共用的云效、GitLab 和 Jenkins 逻辑。

| 路径 | 职责 |
| --- | --- |
| [yunxiao_core/](yunxiao_core/) | 云效、GitLab 和 Jenkins 访问、迭代、分支与开工任务。 |
| [yunxiao_cli.py](yunxiao_cli.py) | 共享命令行入口。 |
| [skills/](skills/) | 用户意图、输入和操作步骤。 |
| [adapters/codex/](adapters/codex/) | Codex 插件清单、打包脚本和 [DevAssist 图标](adapters/codex/assets/logo.svg)。 |
| [.claude-plugin/marketplace.json](.claude-plugin/marketplace.json) | Codex 用于发现本地插件的兼容清单。 |

构建脚本将共享源码和 Codex 清单打包到 `plugins/devassist/`。包内原有 `skills/yunxiao-workflow/scripts/` 命令继续转发给共用业务包。更新团队练习包时运行 `python3 adapters/codex/build.py --workshop`，同步插件和安装脚本，保留原有离线演练。
