import html
import re
from concurrent.futures import ThreadPoolExecutor

from .identifiers import SERIAL_NUMBER

_BREAK_RE = re.compile(r"(?i)<br\b[^>]*>|</(?:p|div|tr|li)>")
# 其余 HTML 标签（以字母开头，避免误伤普通文本中的 “<” 比较符号）。
_TAG_RE = re.compile(r"(?i)</?[A-Za-z][^>]*>")


def collect(items, targets, read_comments, workers=6):
    if workers < 1:
        raise ValueError("workers 必须为正整数")
    scoped = _dedupe_by_id(items)
    records = _read_all(scoped, read_comments, workers)
    warnings = [
        f"读取工作项 {row['id']} 的评论失败：{error}"
        for row, _, error in records
        if error is not None
    ]
    failed_ids = [row["id"] for row, _, error in records if error is not None]
    target_keys = {(t.application.casefold(), t.branch) for t in targets}
    builds = []
    for row, comments, _ in records:
        for comment in comments or []:
            for application, branch, environment, build_number in _parse_rows(
                comment.get("content")
            ):
                if (application.casefold(), branch) in target_keys:
                    builds.append(
                        {
                            "application": application,
                            "branch": branch,
                            "environment": environment,
                            "buildNumber": build_number,
                            "workItem": row,
                            "commentId": comment.get("id"),
                            "recordedAt": comment.get("gmtCreate"),
                            "source": "comment",
                        }
                    )
    coverage = {
        "complete": not failed_ids,
        "requestedIds": [row["id"] for row in scoped],
        "failedIds": failed_ids,
    }
    return builds, warnings, coverage


def index_items(rows, requested_numbers=None):
    scoped = _dedupe_by_id(rows)
    if requested_numbers is not None:
        scoped = _select_by_numbers(scoped, requested_numbers)
    warnings = []
    by_number = {}
    groups = {}
    for row in scoped:
        key = _number_key(row)
        if key is not None:
            groups.setdefault(key, []).append(row)
    for key, group in groups.items():
        if len(group) > 1:
            ids = [item["id"] for item in group]
            warnings.append(
                f"编号 {group[0].get('number')} 对应多个工作项 {ids}，"
                "跳过该编号的 Git 归属"
            )
            continue
        if SERIAL_NUMBER.fullmatch(str(group[0]["number"])):
            by_number[key] = group[0]
    return scoped, by_number, warnings


def _read_all(scoped, read_comments, workers):
    if not scoped:
        return []
    records = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(read_comments, row["id"]) for row in scoped]
        for row, future in zip(scoped, futures):
            try:
                records.append((row, future.result(), None))
            except RuntimeError as error:  # 单个请求失败不能丢掉别人的证据
                records.append((row, [], error))
    return records


def _select_by_numbers(scoped, requested_numbers):
    groups = {}
    for row in scoped:
        key = _number_key(row)
        if key is not None:
            groups.setdefault(key, []).append(row)
    selected_keys = set()
    for number in requested_numbers:
        key = str(number).casefold()
        if key in selected_keys:
            continue
        matches = groups.get(key, [])
        if not matches:
            raise ValueError(f"请求的工作项编号未找到：{number}")
        if len(matches) > 1:
            ids = [row["id"] for row in matches]
            raise ValueError(f"请求的工作项编号歧义，匹配多个工作项 {ids}：{number}")
        selected_keys.add(key)
    return [row for row in scoped if _number_key(row) in selected_keys]


def _dedupe_by_id(rows):
    seen = set()
    scoped = []
    for row in rows:
        if row["id"] not in seen:
            seen.add(row["id"])
            scoped.append(row)
    return scoped


def _number_key(row):
    number = row.get("number")
    return None if number is None else str(number).casefold()


def _parse_rows(content):
    parsed = []
    for line in _plain_lines(content):
        cells = _split_cells(line)
        if len(cells) == 5 and cells[0] == "测试环境构建" and all(cells[1:]):
            parsed.append((cells[1], cells[2], cells[3], cells[4]))
    return parsed


def _plain_lines(content):
    if not isinstance(content, str):
        return []
    text = _BREAK_RE.sub("\n", content)
    text = _TAG_RE.sub("", text)
    return [line.strip() for line in text.splitlines()]


def _split_cells(line):
    text = line.strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|"):
        text = text[:-1]
    cells = []
    for part in text.split("|"):
        part = html.unescape(part).strip()
        cells.append(part.strip("`").strip())
    return cells
