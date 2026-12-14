---
name: gitlab
description: 使用已配置的 GitLab 查询与云效需求或任务有关的代码分支、提交和合并请求，并将已确认的 MR 链接写回云效评论。
---

# GitLab 协作

用 [共享 CLI](../../yunxiao_cli.py) 的 `config` 查看 `gitlabHost`，作为本次的 `gitlab_host`。通过用户提供的 MR 链接、仓库 URL 或当前 Git checkout 的 `git remote get-url origin` 定位仓库并核对主机。分支或提交可从 `git status --short --branch`、`git branch --show-current`、`git log` 查询。没有唯一对应的仓库时，使用用户补充的仓库路径或 MR URL。

## 查询合并请求

远程查询使用 `glab`。需要配置时，由用户在本地终端运行 `glab auth login --hostname "$gitlab_host"`，用 `glab auth status --hostname "$gitlab_host"` 检查连接。 [GitLab CLI 认证](https://docs.gitlab.com/cli/authentication/)

给 `--repo` 传完整仓库 URL，例如 `https://gitlab.example.com/group/project`。从 `/-/merge_requests/<iid>` 形式的链接中分别提取仓库路径和 MR 的项目内编号。

```bash
glab mr list --repo "$repo_url" --reviewer @me
glab mr view "$iid" --repo "$repo_url" --output json
glab mr diff "$iid" --repo "$repo_url"
```

根据任务执行所需命令。查看开放中的 MR 时可按本地分支用 `--source-branch` 筛选列表。回报标题、状态、分支和 GitLab 返回的 `web_url`。在本地 checkout 查询提交时，也可按云效工作项编号过滤提交信息。

## 回填云效

用户明确要求关联时，用核对过的 MR 链接和必要的状态摘要起草评论，通过[任务评论](../task-comments/SKILL.md)发布到对应云效工作项。先读已有评论，保留已有的同一 MR 回链。用户只要求查询或整理时，提供 MR 链接及对应的任务编号供核对。
