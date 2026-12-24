# 配置与来源

只用已有日志时无需配置。在线读取沿用团队配置文件 ~/.config/yunxiao-plugin/config.json 或 YUNXIAO_CONFIG_PATH。把下面的 troubleshooting 合入原 JSON，保留其他键，只填实际使用的部分。示例地址和标识均为虚构。每个环境独立配置，uat、test、production 互不回退。链接只填 HTTPS 根地址或实例路径前缀，不含参数、账号或登录票据。

**生产环境默认查 ES**。`--sources` 的 `defaultSource` 表示查询偏好，只有出现 `elasticsearch.url` 才说明已登记实例，读取权限需另行核实。直查 ES 需配置生产实例、索引和实际字段。只有 Kibana 权限时用 Discover 查询生产 ES。需要容器日志时，可从已登录的 Kubernetes Dashboard 下载，配置 `adminUrl` 即可。仅在获准直连时填写 `context` 和 `namespace`。

```json
{
  "troubleshooting": {
    "uat": {
      "kubernetes": {
        "adminUrl": "https://cluster.example.com",
        "context": "team-uat",
        "namespace": "uat-apps"
      },
      "langfuse": {
        "url": "https://lf-uat.example.com",
        "apiVersion": 1,
        "publicKey": "pk-lf-example",
        "environment": "uat"
      }
    },
    "production": {
      "kubernetes": {
        "adminUrl": "https://cluster-prod.example.com"
      },
      "kibanaUrl": "https://kibana.example.com",
      "elasticsearch": {
        "url": "https://es.example.com:9200",
        "index": "prod-api-*",
        "fields": {
          "time": "@timestamp",
          "requestId": "syntra.request_id.keyword",
          "traceId": "cf.trace_id.keyword",
          "runId": "cf.deerflow.run.id.keyword",
          "threadId": "cf.deerflow.thread.id.keyword",
          "app": "service.name.keyword"
        }
      },
      "langfuse": {
        "url": "https://lf.example.com",
        "apiVersion": 2,
        "projectId": "example-project",
        "environment": "production"
      }
    }
  }
}
```

## 账号和隔离

下列命令在插件或仓库根目录执行。先只看当前环境已配置的入口。需要 API 时由本人在终端隐藏输入，只用有读取权限的账号。按服务和环境验证并保存到系统凭据库。不要将密码、API Key 或 Secret Key 写进 JSON、命令行或对话。

```bash
python3 yunxiao_cli.py troubleshoot --env uat --sources
python3 yunxiao_cli.py troubleshoot --env production --sources
python3 yunxiao_cli.py troubleshoot --env production --configure elasticsearch
python3 yunxiao_cli.py troubleshoot --env uat --configure langfuse
python3 yunxiao_cli.py troubleshoot --env production --configure langfuse
```

轮换时重跑对应命令。将 `--configure` 换成 `--clear` 可移除该环境的本机凭据。切换实例、索引或项目后重新配置。更新失败时保留原账号。只用网页登录、下载文件或 kubectl 时不用配置 API 账号。

## 读取范围

- **集群管理页与文件**　可直接传 UTF-8 日志、JSONL、JSON 数组、Elasticsearch hits、[Kibana Discover CSV](https://www.elastic.co/docs/explore-analyze/discover/export-discover-session)、Langfuse trace JSON、gzip 或 ZIP。CSV 选择时间、标识、服务、事件、状态码等列，时间尽量使用带时区的 ISO 格式。压缩包按成员读取，每文件最多处理 64 MiB，单份 JSON 或 CSV 上限 16 MiB，逐行日志单行上限 1 MiB，ZIP 最多 64 个成员。未带时区的文本可用 `--log-zone` +08:00 指定实际偏移。分析器只输出事件字段，保留原件供本人在授权位置复核。
- **Kubernetes**　使用本机已有 kubeconfig 和当前环境配置的 context、namespace，按 Pod 运行 [kubectl logs](https://kubernetes.io/docs/reference/kubectl/generated/kubectl_logs/)。容器重启后另查 `--previous`。每个 Pod 自起点起最多取 8 MiB，在本机按结束时间过滤。无法确认 Pod 时先用管理页或限定了同一 context、namespace 与应用标签的只读 Pod 列表核实，避免遗漏其他副本。
- **Elasticsearch**　配置专属日志索引或固定前缀。共享索引还需同时填写 fields.env 的精确字段和 elasticsearch.environment 的实际标签。按映射使用 [term 精确查询](https://www.elastic.co/docs/reference/query-languages/query-dsl/query-dsl-term-query)，字段应可精确检索。默认时间为 @timestamp，ID 字段默认 request_id、trace_id、run_id、thread_id、session_id，应用为 service.name。验证时做零条命中的搜索。查询按时间升序最多取 500 条，超过时缩小窗口。默认使用已编码的 API Key，使用 HTTP Basic 时在 elasticsearch 中增加 username 并在验证命令里输入密码。只有 Kibana 页面权限时直接用 Discover。
- **Langfuse**　按[官方版本说明](https://langfuse.com/docs/api-and-data-platform/features/public-api)配置。Cloud 或自建 v4 用 apiVersion 2 和 projectId，仅请求 core、basic 字段。自建 v3 用 apiVersion 1 和 publicKey，按 trace 查询，返回的输入输出不进入报告。environment 取项目实际标签。一次最多读取 5 页，每页 100 条。v2 可用 `--session-id` 查指定 session。共用项目时必须核实环境标签。也可在[详情页导出 JSON](https://langfuse.com/faq/all/export-single-trace-or-session)后传 `--log`。
- **报告**　按 UTC 排序。status 为 no_matches 表示在所查范围内没有匹配记录，partial 表示存在跳过、截断或失败，unavailable 表示所有来源都失败。otherEnvironment 和 otherId 为被排除的记录数，noEnvironmentTag 代表只能通过来源核对环境。timelineOmitted 只代表展示上限，可用 `--limit` 200 或缩小查询。多个来源可能重复记录同一请求，异常事件数不能当成受影响人数。
