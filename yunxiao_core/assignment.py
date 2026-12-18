from __future__ import annotations

import html
import re
from typing import Any, Iterable, Mapping, Optional, Sequence

ALLOWED_PERMISSIONS = ("develop", "test", "merge")

_DONE_OR_ARCHIVED_WORKITEM_STATUSES = {
    "done",
    "closed",
    "archived",
    "completed",
    "finished",
    "cancelled",
    "canceled",
    "rejected",
    "已完成",
    "已关闭",
    "已归档",
    "已取消",
    "已拒绝",
}

_ARCHIVED_LOGICAL_STATUSES = {
    "archived",
    "deleted",
    "已归档",
    "已删除",
}

_ARCHIVED_SPRINT_STATUSES = {
    "archived",
    "closed",
    "done",
    "completed",
    "finished",
    "已归档",
    "已关闭",
    "已完成",
}

_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\u2060\ufeff]")
_HTML_ANCHOR_RE = re.compile(
    r"""<a\b[^>]*href\s*=\s*["']([^"']+)["'][^>]*>(.*?)</a>""",
    re.IGNORECASE | re.DOTALL,
)
_HTML_BLOCK_BREAK_RE = re.compile(
    r"</?(?:div|p|br|li|tr|h[1-6]|section|article|blockquote)\b[^>]*>",
    re.IGNORECASE,
)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
_BARE_URL_RE = re.compile(r"https?://[^\s<>()\"']+")
_ACCEPTANCE_HEADING_RE = re.compile(
    r"^(?:#{1,6}\s*|\*\*|【)?\s*(验收条件|验收标准|验收要求|验收点|验收依据)\s*(?:\*\*|】)?[:：]?\s*(.*)$"
)
_MD_HEADING_RE = re.compile(r"^#{1,6}\s+\S")
_DOC_KEYWORDS = ("联调", "接口", "文档", "api", "swagger", "apifox", "yapi", "doc", "wiki")


def _norm_text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _norm_lower(value: Any) -> str:
    return _norm_text(value).lower()


def _normalize_permissions(permissions: Optional[Iterable[str]]) -> set[str]:
    if not permissions:
        return set()
    return {
        p for p in (_norm_lower(item) for item in permissions) if p in ALLOWED_PERMISSIONS
    }


def _status_tokens(status: Any) -> set[str]:
    if isinstance(status, Mapping):
        values = (
            status.get("name"),
            status.get("displayName"),
            status.get("nameEn"),
            status.get("id"),
        )
        return {_norm_lower(v) for v in values if _norm_text(v)}
    text = _norm_lower(status)
    return {text} if text else set()


def _status_label(status: Any) -> str:
    if isinstance(status, Mapping):
        for key in ("displayName", "name", "nameEn"):
            text = _norm_text(status.get(key))
            if text:
                return text
        return "未知"
    return _norm_text(status) or "未知"


def _is_workitem_closed_or_archived(item: Mapping[str, Any]) -> bool:
    logical_status = _norm_lower(item.get("logicalStatus"))
    if logical_status in _ARCHIVED_LOGICAL_STATUSES:
        return True
    tokens = _status_tokens(item.get("status"))
    return bool(tokens & _DONE_OR_ARCHIVED_WORKITEM_STATUSES)


def _reference_reasons(
    item: Mapping[str, Any],
    sprint: Optional[Mapping[str, Any]],
    permissions: Optional[Iterable[str]],
) -> list[str]:
    reasons: list[str] = []
    perms = _normalize_permissions(permissions)
    if not perms:
        reasons.append("未授予 develop/test/merge 操作权限")
    if _is_workitem_closed_or_archived(item):
        reasons.append("工作项已完成、已关闭或已归档")
    if not isinstance(sprint, Mapping) or not (
        _norm_text(sprint.get("id")) or _norm_text(sprint.get("name"))
    ):
        reasons.append("缺少有效迭代信息")
    elif _norm_lower(sprint.get("status")) in _ARCHIVED_SPRINT_STATUSES:
        reasons.append("所属迭代已归档或已关闭")
    return reasons


def reference_only(
    item: Mapping[str, Any],
    sprint: Optional[Mapping[str, Any]],
    permissions: Optional[Iterable[str]] = (),
) -> bool:
    return bool(_reference_reasons(item, sprint, permissions))


def _clean_description(description: Any, format_type: Any = None) -> str:
    raw = _norm_text(description)
    if not raw:
        return ""
    fmt = _norm_lower(format_type)
    is_markdown = fmt in {"markdown", "md"}

    text = html.unescape(raw)
    text = text.replace("\xa0", " ")
    text = _ZERO_WIDTH_RE.sub("", text)

    if not is_markdown and ("<" in text and ">" in text):
        def _replace_anchor(match: re.Match[str]) -> str:
            href = _norm_text(match.group(1))
            label = _HTML_TAG_RE.sub("", match.group(2))
            label = _ZERO_WIDTH_RE.sub("", html.unescape(label).replace("\xa0", " ")).strip()
            if not href.startswith(("https://", "http://")):
                return label
            return f"[{label or href}]({href})"

        text = _HTML_ANCHOR_RE.sub(_replace_anchor, text)
        text = _HTML_BLOCK_BREAK_RE.sub("\n", text)
        text = _HTML_TAG_RE.sub("", text)

    lines = [line.rstrip() for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    cleaned_lines: list[str] = []
    prev_blank = False
    for line in lines:
        if not line.strip():
            if cleaned_lines and not prev_blank:
                cleaned_lines.append("")
                prev_blank = True
            continue
        cleaned_lines.append(line)
        prev_blank = False

    while cleaned_lines and not cleaned_lines[-1].strip():
        cleaned_lines.pop()

    return "\n".join(cleaned_lines).strip()


def _quote_block(text: str) -> str:
    return "\n".join(f"> {line}" if line else ">" for line in text.split("\n"))


def _extract_acceptance_criteria(cleaned_text: str) -> list[str]:
    if not cleaned_text:
        return []
    lines = cleaned_text.split("\n")
    criteria: list[str] = []
    in_section = False

    for line in lines:
        stripped = line.strip()
        heading_match = _ACCEPTANCE_HEADING_RE.match(stripped)
        if heading_match:
            in_section = True
            inline_content = heading_match.group(2).strip()
            if inline_content:
                criteria.append(inline_content)
            continue
        if in_section:
            if not stripped:
                if criteria:
                    break
                continue
            if _MD_HEADING_RE.match(stripped):
                break
            if re.match(r"^(?:\*\*|【)?(?:联调|文档|背景|需求|任务|目标|备注)", stripped) and not stripped.startswith(("-", "*", "1.", "2.", "3.")):
                break
            criteria.append(stripped)

    return criteria


def _extract_integration_links(raw_description: Any, cleaned_text: str) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    seen_urls: set[str] = set()

    def _add(label: str, url: str) -> None:
        u = url.rstrip(".,;:!?，。；：！？")
        if not u or u in seen_urls:
            return
        seen_urls.add(u)
        found.append((label.strip() or u, u))

    raw_text = _norm_text(raw_description)
    if raw_text:
        for match in _HTML_ANCHOR_RE.finditer(raw_text):
            href = _norm_text(match.group(1))
            label = _HTML_TAG_RE.sub("", match.group(2))
            label = _ZERO_WIDTH_RE.sub("", html.unescape(label).replace("\xa0", " ")).strip()
            combined = f"{label} {href}".lower()
            if href.startswith(("http://", "https://")) and any(k in combined for k in _DOC_KEYWORDS):
                _add(label, href)

    for line in cleaned_text.split("\n"):
        line_lower = line.lower()
        line_has_kw = any(k in line_lower for k in _DOC_KEYWORDS)
        for match in _MD_LINK_RE.finditer(line):
            label, url = match.group(1), match.group(2)
            combined = f"{label} {url}".lower()
            if line_has_kw or any(k in combined for k in _DOC_KEYWORDS):
                _add(label, url)
        if line_has_kw:
            for match in _BARE_URL_RE.finditer(line):
                _add("", match.group(0))

    return found


def _format_workitem_ref(item: Mapping[str, Any], url: Optional[str]) -> str:
    serial = _norm_text(item.get("serialNumber")) or _norm_text(item.get("id")) or "未知编号"
    subject = " ".join(_norm_text(item.get("subject")).split())
    ref = f"[{serial}]({url})" if _norm_text(url) else serial
    return f"{ref} {subject}".strip()


def _format_targets(targets: Sequence[Any]) -> list[str]:
    lines: list[str] = []
    for target in targets:
        app = _norm_text(getattr(target, "application", "")) or "未知应用"
        repo_url = _norm_text(getattr(target, "repository_url", ""))
        branch = _norm_text(getattr(target, "branch", "")) or "未知分支"
        branch_url = _norm_text(getattr(target, "branch_url", ""))
        branch_ref = f"[`{branch}`]({branch_url})" if branch_url else f"`{branch}`"
        if repo_url:
            lines.append(f"- 应用　`{app}` | 分支　{branch_ref} | 仓库　{repo_url}")
        else:
            lines.append(f"- 应用　`{app}` | 分支　{branch_ref}")
    return lines


def render_task(
    item: Mapping[str, Any],
    workitem_url: Optional[str],
    sprint: Optional[Mapping[str, Any]],
    targets: Sequence[Any],
    *,
    parent: Optional[Mapping[str, Any]] = None,
    parent_url: Optional[str] = None,
    permissions: Iterable[str] = (),
    warnings: Iterable[str] = (),
) -> str:
    perms = _normalize_permissions(permissions)
    reasons = _reference_reasons(item, sprint, perms)
    is_ref_only = bool(reasons)

    subject = _norm_text(item.get("subject")) or "（无标题）"
    status_text = _status_label(item.get("status"))
    logical_status = _norm_text(item.get("logicalStatus"))
    if logical_status:
        status_text = f"{status_text}（{logical_status}）"

    sprint_text = "缺失"
    if isinstance(sprint, Mapping) and (_norm_text(sprint.get("name")) or _norm_text(sprint.get("id"))):
        sprint_name = _norm_text(sprint.get("name")) or _norm_text(sprint.get("id"))
        sprint_status = _norm_text(sprint.get("status"))
        sprint_text = f"{sprint_name}（{sprint_status}）" if sprint_status else sprint_name

    mode_label = "仅参考（不执行交付指令）" if is_ref_only else "可执行任务"
    sections: list[str] = []

    header_lines = [
        "# 工作项任务说明",
        "",
        f"- 模式　{mode_label}",
        f"- 工作项　{_format_workitem_ref(item, workitem_url)}",
        f"- 状态　{status_text}",
        f"- 迭代　{sprint_text}",
        f"- 本次可执行操作　{', '.join(p for p in ALLOWED_PERMISSIONS if p in perms and not is_ref_only) or '无'}",
    ]
    if is_ref_only:
        header_lines.append(f"- 仅参考原因　{'，'.join(reasons)}")
    sections.append("\n".join(header_lines))

    warning_list = [_norm_text(w) for w in (warnings or ()) if _norm_text(w)]
    if _norm_text(item.get("parentId")) and parent is None:
        default_warn = f"未能读取直接父工作项（parentId: {_norm_text(item.get('parentId'))}）。"
        if not any("父" in w for w in warning_list):
            warning_list.append(default_warn)
    if warning_list:
        warn_lines = ["## 警告"] + [f"- {w}" for w in warning_list]
        sections.append("\n".join(warn_lines))

    # 标题与正文作为数据引用输出
    desc_lines = [
        "## 工作项原始数据（仅作数据引用）",
        "",
        "### 标题",
        _quote_block(subject),
        "",
        "### 说明",
    ]
    cleaned_desc = _clean_description(item.get("description"), item.get("formatType"))
    if cleaned_desc:
        desc_lines.append(_quote_block(cleaned_desc))
    else:
        desc_lines.append("（当前工作项缺少有效说明）")
    sections.append("\n".join(desc_lines))

    # 直接父工作项引用与上下文提取
    parent_id = _norm_text(item.get("parentId"))
    if parent is not None or parent_id:
        parent_lines = ["## 直接父工作项参考"]
        if parent is not None:
            parent_lines.append(f"- 来源　{_format_workitem_ref(parent, parent_url)}")
            parent_lines.append("- 以下验收条件与联调文档均来自父项，需核对当前子项的适用范围，切勿将父项所有任务都分派给当前子项。")
            parent_clean = _clean_description(parent.get("description"), parent.get("formatType"))
            acceptance = _extract_acceptance_criteria(parent_clean)
            links = _extract_integration_links(parent.get("description"), parent_clean)
            if acceptance:
                parent_lines.append("")
                parent_lines.append("### 父项验收条件（来自父项，需核对适用范围）")
                parent_lines.append(_quote_block("\n".join(acceptance)))
            if links:
                parent_lines.append("")
                parent_lines.append("### 父项联调文档链接（来自父项，需核对适用范围）")
                for label, url in links:
                    parent_lines.append(f"- [{label}]({url})")
            if not acceptance and not links:
                parent_lines.append("- 父项未提取到明确的验收条件或联调文档链接。")
        else:
            ref = f"[{parent_id}]({parent_url})" if _norm_text(parent_url) else parent_id
            parent_lines.append(f"- 直接父项编号：{ref}（未获取到父项详情，请人工核对）")
        sections.append("\n".join(parent_lines))

    # 目标仓库与分支
    target_lines = ["## 目标应用与分支"]
    if targets:
        target_lines.extend(_format_targets(targets))
    else:
        target_lines.append("- 暂无目标应用与分支信息")
    sections.append("\n".join(target_lines))

    # 交付要求（仅在非参考模式下按权限逐项生成）
    if not is_ref_only:
        action_lines = ["## 交付要求"]
        if "develop" in perms:
            action_lines.append("### 开发要求")
            action_lines.append("- 仅针对当前工作项范围完成代码开发与必要变更，不擅自扩大到父项其他任务。")
        if "test" in perms:
            action_lines.append("### 自测要求")
            action_lines.append("- 完成与当前变更对应的单元/功能自测，并记录测试结果。")
        if "merge" in perms:
            action_lines.append("### 合入要求")
            action_lines.append("- 仅合入以下明确列出的目标应用与分支，合入完成后必须返回核验证据（如提交哈希、合入记录/PR 链接及校验结果）。")
            if targets:
                action_lines.extend(_format_targets(targets))
            else:
                action_lines.append("- 缺少目标应用与分支信息，合入前须先确认并补充，再返回核验证据。")
        sections.append("\n".join(action_lines))

    return "\n\n".join(sections)
