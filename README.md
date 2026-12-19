<img src="adapters/codex/assets/logo.png" width="88" height="88" alt="DevAssist">

# DevAssist

**Codex 里的本地开发工作流**

在本地项目里给 Codex 一条云效工作项链接，先查清楚这次要改什么、怎么验收、合到哪条分支。写完代码，再对照 GitLab 的合入提交和 Jenkins 的构建记录，确定测试环境该验哪一版。

[下载分享 PPT](docs/workshop/DevAssist.pptx?raw=1) · [下载团队练习包](docs/workshop/DevAssist-workshop.zip?raw=1) · [让 Codex 安装](#让-codex-安装)

练习包解压后打开 `开始使用.html`，可以复制安装提示词，也可以跟着 DEV-27 练一次提测和发布。离线演练只需要 Python 3.9+ 和 Git 2.38+，不需要 Token。运行 `python3 demo.py --step` 时，脚本在临时仓库里操作，UAT 和生产部署使用模拟记录。

## 一条需求怎么走到上线

1. **需求评审通过后**，创建技术需求并关联原业务需求。拆成可验收的工作项，排进迭代，登记各应用的测试分支。
2. 在对应仓库的 `feat` 分支上**开发和自测**，补上回归测试。合入前检查功能分支和迭代测试分支是否落后于主干，有没有冲突或多带的提交。
3. **提测前**，把通过检查的功能分支合入本轮 `test` 分支并推送。从 `test` 部署到 UAT，核对提交、构建号和环境部署记录，再交给测试同事验收。
4. **UAT 验收通过后**，从验收的那次提交拉出 `prod` 分支，从 `prod` 部署到生产。生产验证通过后，把 `prod` 合回主干（`main` 或 `master`）。

DevAssist 通过本机的 `aliyun devops`、Git、`glab` 和 Jenkins 查询记录。合入、推送和部署要按项目的授权和发布流程执行。 [云效 CLI 文档](https://help.aliyun.com/zh/yunxiao/developer-reference/) · [GitLab CLI 文档](https://docs.gitlab.com/cli/)

[让 Codex 安装](#让-codex-安装) · [在 Codex 中使用](#在-codex-中使用) · [安装与连接](#安装与连接) · [从终端调用](#从终端调用) · [项目结构](#项目结构)

## 让 Codex 安装

把这段话复制到本地 Codex 对话里。

```text
https://github.com/dingquanxun/DevAssist
请在 Codex 桌面端安装 DevAssist。已有本地副本时，先核对来源再更新。
检查并补齐依赖，运行 python3 scripts/install.py，确认已启用。
把首次配置命令发给我。云效 Token 我自己在本机填，别在对话里索取或显示。
```

装好后，只需在这台电脑上配置一次。

1. 点云效工作台右上角头像，进入「个人设置」→「个人访问令牌」，[新建 Token](https://help.aliyun.com/zh/yunxiao/developer-reference/obtain-personal-access-token/)。首次查询按需勾选读取本人信息、组织列表、项目、工作项和迭代的权限。
2. 在自己的终端运行安装结果里的 [`configure_token.py`](scripts/configure_token.py) 完整命令。按提示粘贴 Token，输入会隐藏。中心版只有一个组织时自动选中，有多个时选一次。Region 版先按[连接云效](#连接云效)提供实例 HTTPS 地址，核对地址后再继续。
3. 看到「云效账号已保存」就可以关闭终端。以后直接打开 Codex 桌面端，在项目里新开对话，发 `$devassist:agent-start 帮我看 <子任务链接> 的验收标准和测试分支，只查询。`

DevAssist 将验证过的账号保存在当前用户的系统凭据库。macOS 使用钥匙串，Windows 使用凭据管理器，Linux 需要桌面 Secret Service 和 `/usr/bin/secret-tool`。首次访问时系统可能要求授权。Token 过期、撤销或需要换组织时，重新运行同一条配置命令。给命令加 `--clear` 可删除本机保存的账号，云效端的撤销操作仍要在云效完成。

**已经装过旧版的同事**可以沿用原来的本地目录。确认 `origin` 指向 `dingquanxun/yunxiao-plugin` 后，可以运行 `git remote set-url origin https://github.com/dingquanxun/DevAssist.git` 更新地址。拉取更新后，在原目录运行 `python3 scripts/install.py`。脚本先安装并验证 `devassist@devassist-local`，再移除同一目录的旧插件和旧市场注册。其他目录的插件源保持原样。

在 Codex 新开对话，用 `$devassist:agent-start` 试查一条工作项。以前保存的提示词只需要把冒号前的技能前缀换成 `$devassist`，冒号后的技能名不变。已保存的有效 Token、组织、团队配置和环境变量继续使用。

<details>
<summary>安装脚本的行为、依赖和排查方法</summary>

- 由 Codex 准备 Git 和 Python 3.9+。新安装可放在 `~/.local/share/DevAssist`。若之前装过 DevAssist 或原云效插件，先用 `codex plugin marketplace list --json` 核对原目录和仓库来源。需要更新时，仅对来源一致、工作区干净的默认分支执行 `git pull --ff-only`。不要覆盖另一个同名源。
- 在仓库根目录执行 [`python3 scripts/install.py`](scripts/install.py)。脚本检查 Git 2.38+、Codex CLI、阿里云 CLI 和云效扩展，按需用本机已有的 Homebrew、npm 或 `aliyun plugin install` 补装。缺少适用的包管理器时，请 Codex 根据操作系统按[官方说明](#安装与连接)补齐缺项，确认 PATH 生效后重跑。Windows 有 Python 启动器时可用 `py -3 scripts/install.py`。
- 从旧市场迁移时，如果 Python 3.9 或 3.10 提示缺少 TOML 解析器，改用 Python 3.11+ 或安装 `tomli` 再运行。若旧市场还有其他插件或自定义设置，脚本会保留原配置并提示核对。
- 脚本构建插件、注册本地源，并核对启用状态、版本和实际安装内容。重复运行会跳过已通过的步骤。`--check` 只检查。`--with-gitlab` 额外准备查询 MR 的 `glab`。GitLab、Jenkins 的授权按需配置。
- 安装和离线检查不会读取凭据库。请本人在本机运行配置命令，不在参数、聊天、仓库或 Codex 配置文件中填写 Token。账号信息与配置时的阿里云 CLI 路径一起保存在系统凭据库，插件只向对应云效 CLI 进程传入保存的 Token。更换 CLI 安装位置时也要重新配置。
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
| 合入前检查 | `$devassist:gitlab 只读检查 <仓库目录> 中的 <功能分支> 合入 <迭代链接> 登记的 API 测试分支，列出落后 main 的提交、额外变更和冲突。` |
| 收尾并录入工时 | `$devassist:sprint-closeout 在 <迭代链接> 中将 <任务编号> 设为已完成，实际工时填写 5.5 小时。` |
| 查评论或发布进展 | `$devassist:task-comments 给 <工作项链接> 发布评论「联调已通过，待测试环境回归」。` |
| 查 GitLab 合并请求 | `$devassist:gitlab 核对 <GitLab MR 链接> 的状态、源分支和目标分支。` |
| 查 Jenkins 构建 | `$devassist:yunxiao-workflow 查 <迭代链接> 里 Web 的 test 分支及最新匹配的 Jenkins 构建，Job 是 <Jenkins Job 链接>。` |

需要排查 Flow 时，可以用 `$devassist:yunxiao-workflow` 查询指定流水线的运行记录和失败日志。

产品需求来自业务需求池，技术需求在研发项目承接时关联原需求。拆分后可以继续要求把草稿写成子任务，再安排排期。跨项目汇总按实际迭代 ID 查工作项，工时字段和完成状态按各工作项所在项目的配置处理。收尾缺少实际工时的任务会列为待补。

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

### 构建并安装插件

在项目根目录执行以下命令。构建需要 Python 3.9 或以上版本，命令行安装使用 Codex CLI。

```bash
python3 adapters/codex/build.py
python3 yunxiao_cli.py doctor --compare plugins/devassist
codex plugin marketplace add .
codex plugin add devassist@devassist-local
codex plugin list --marketplace devassist-local
```

更新时重新构建，再运行 `codex plugin add devassist@devassist-local`。桌面端也可以在构建和注册后，选择 `devassist-local` 市场并安装 DevAssist。旧版升级请使用上面的安装脚本，让它一并处理旧注册。 [Codex 本地插件安装](https://developers.openai.com/plugins/build/plugins#how-local-marketplaces-work)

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

三个字段均可省略。GitLab 默认使用 `gitlab.com`。省略项目名称时，在请求中提供项目链接或名称。令牌通过本机凭据管理器或环境变量传入。

### 连接云效

安装阿里云 CLI 后，加载云效命令。已经能运行 `aliyun devops version` 时可直接配置凭据。 [阿里云 CLI 安装](https://help.aliyun.com/zh/cli/install-update-alibaba-cloud-cli)

```bash
aliyun plugin install --names aliyun-cli-devops
aliyun devops version
```

桌面端优先使用上面的[一次性配置](#让-codex-安装)。仅在直接使用阿里云 CLI、配置 Region 实例地址或沿用旧环境时，按下表准备对应的变量。中心版使用个人访问令牌和组织 ID，Region 版使用个人访问令牌和实例的 API 接入地址。 [云效 CLI 配置](https://help.aliyun.com/zh/yunxiao/developer-reference/)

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

检查本地分支和提交可以复用 Git 的仓库读权限。查远端合并请求（MR）的详情时，DevAssist 会调用 `glab`。只查云效时，`workitem` 可加 `--no-gitlab`，云效里已经登记的 MR 链接仍会保留。

1. 让 Codex 在 DevAssist 仓库执行 `python3 scripts/install.py --with-gitlab`。把下面的 `gitlab.example.com` 换成团队配置中 `gitlabHost` 的域名。先运行 `glab auth status --hostname gitlab.example.com`。如果已经登录，直接验证一条 MR。
2. **创建个人令牌**。在企业 GitLab 点头像 → Edit profile → Access → Personal access tokens → Generate token。需要选类型时选 Legacy token。填名称和到期日，按团队授权选权限。暂停投屏后生成并复制。[个人令牌入口](https://docs.gitlab.com/user/profile/personal_access_tokens/)
3. **本人在本机终端登录**。在第一条命令的交互提示里选 Token 并粘贴，优先使用系统凭据库。登录结束后再执行第二条命令。不要把 Token 写进参数或 `config.json`，也不要用 `--show-token` 展示凭据。[登录方式](https://docs.gitlab.com/cli/auth/login/) · [检查登录状态](https://docs.gitlab.com/cli/auth/status/)

```bash
glab auth login --hostname gitlab.example.com
glab auth status --hostname gitlab.example.com
```

[GitLab CLI 的认证文档](https://docs.gitlab.com/cli/authentication/)列出了 `api` 和 `write_repository`，两项都含写权限。只获准查询时，先向管理员确认团队支持的授权方式。团队禁用了个人令牌时，可按公司规定使用浏览器登录。

在 Codex 新开对话，发 `$devassist:gitlab 只读核对〈MR 链接〉的状态、源分支和目标分支。` 对照网页核对结果。如果登录成功却查不到，先检查域名和本人对该项目的访问权限。

### 连接 Jenkins

先在浏览器里打开一个能看到构建记录的 Job。点右上角用户名 → Security → API Token → Add new Token，填 `DevAssist`，点 Generate。暂停投屏后复制并保存令牌。也可以在实例根地址后加 `/me/security` 进入个人设置。旧版入口可能叫 Configure。API Token 沿用本人账号权限，查询记录无需触发构建。[个人 API Token](https://www.jenkins.io/doc/book/system-administration/authenticating-scripted-clients/) · [Jenkins 读取权限](https://www.jenkins.io/doc/book/security/access-control/permissions/)

**DevAssist 从执行查询的进程读取以下变量**。`configure_token.py` 只保存云效账号。团队有凭据管理工具时，请让它在运行查询时提供前三项。不要把 Token 填进 Git 仓库、聊天、团队配置或命令行参数。

| 变量 | 填写内容 |
| --- | --- |
| `JENKINS_URL` | 实例 HTTPS 根地址，保留路径前缀，例如 `https://ci.example.com/jenkins`。 |
| `JENKINS_USER` | 本人的 Jenkins 用户 ID。 |
| `JENKINS_API_TOKEN` | 刚生成的个人 API Token。 |
| `JENKINS_JOBS` | 可选。将迭代应用名对应到 Job 页面，例如 `{"Web":"https://ci.example.com/jenkins/job/web/"}`。 |

**临时验证**。在仓库根目录，用本机的 Bash 或 Zsh 一次复制运行下方整段。按提示填写地址、用户 ID、Job 页面链接和 Token。将返回的 `number`、`result`、`url` 与网页核对。这次查询结束，临时变量就失效。已经打开的桌面应用不会继承这次输入。

```bash
(
  set +x
  printf 'Jenkins HTTPS 根地址  '
  read -r JENKINS_URL || exit 1
  printf 'Jenkins 用户 ID  '
  read -r JENKINS_USER || exit 1
  printf '同一实例的 Job 页面链接  '
  read -r job_url || exit 1
  printf '个人 API Token（隐藏输入）  '
  read -rs JENKINS_API_TOKEN || exit 1
  printf '\n'
  export JENKINS_URL JENKINS_USER JENKINS_API_TOKEN
  python3 yunxiao_cli.py jenkins-build --job-url "$job_url"
)
```

**在 Mac 上关掉终端后查询**。可以使用[练习包里的钥匙串示例](docs/workshop/jenkins_macos.py)。这个示例只读取指定 Job 的最新构建。它不会给其他命令设置全局变量，也不会修改云效或 GitLab 的账号。

1. 打开「钥匙串访问」，选择「登录」钥匙串，按 ⌘N 创建密码项目。[Apple 快捷键说明](https://support.apple.com/guide/keychain-access/kyca699a9058/mac)
2. 项目名称填 `DevAssist Jenkins https://ci.example.com`。保留前两个词和空格，把网址换成自己的完整实例根地址，末尾不加斜杠。账户填用户 ID，密码填个人 API Token，点「添加」。
3. 在 Codex 桌面端打开解压后的练习包，发 `用 jenkins_macos.py 查〈根地址〉下的〈Job 链接〉，用户 ID 填〈ID〉。只给我构建号、结果和链接。` 首次访问时核对系统授权提示。也可以在仓库根目录运行下面的命令，替换三个示例值。

```bash
python3 -I docs/workshop/jenkins_macos.py "https://ci.example.com" "lin" "https://ci.example.com/job/web/"
```

迭代自动匹配多个 Job 时，需要为 `sprint-query detail` 提供上述环境变量。普通流水线填 Job 链接，多分支流水线可填父 Job 链接，插件按登记的分支选出子 Job。临时覆盖某项映射用 `--jenkins-job 应用名 Job链接`。对照构建记录后，还要核对实际部署和验收记录。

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

构建脚本将共享源码和 Codex 清单打包到 `plugins/devassist/`。包内原有 `skills/yunxiao-workflow/scripts/` 命令继续转发给共用业务包。
