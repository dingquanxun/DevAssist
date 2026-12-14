"""Read and extend the application branch table in a Projex sprint description."""

from dataclasses import dataclass
import html
from html.parser import HTMLParser
import re
from urllib.parse import quote, unquote, urlsplit

from .settings import settings


HEADERS = (
    {"应用", "应用名", "应用名称"},
    {"仓库", "仓库链接", "完整仓库链接", "gitlab仓库", "gitlab仓库链接"},
    {"分支名", "test分支", "目标test分支", "目标test分支及链接", "测试分支", "目标测试分支"},
)
PROJECT_PATH = re.compile(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+\Z")
BRANCH_NAME = re.compile(r"[^\s\x00-\x1f\x7f`]+\Z")
MARKDOWN_LINK = re.compile(r"\[(.+)\]\(<?(https://[^\s()<>]+)>?\)\Z")
TABLE_COLUMNS = ("应用", "仓库", "分支名")


@dataclass(frozen=True)
class BranchTarget:
    application: str
    project: str
    branch: str

    @property
    def repository_url(self):
        return f"https://{settings().gitlab_host}/{self.project}"

    @property
    def branch_url(self):
        return f"{self.repository_url}/-/tree/{quote(self.branch, safe='/')}"


@dataclass
class DescriptionTable:
    rows: list
    insert_at: int
    rich_text: bool = False


class HtmlTables(HTMLParser):
    """Collect table cells and link addresses from the rich-text editor."""

    def __init__(self, description):
        super().__init__()
        self.tables = []
        self.table = self.row = self.cell = None
        self.line_starts = [0, *(match.end() for match in re.finditer("\n", description))]
        self.feed(description)

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.table = DescriptionTable([], -1, rich_text=True)
            self.tables.append(self.table)
        elif tag == "tr" and self.table is not None:
            self.row = []
            self.table.rows.append(self.row)
        elif tag in {"td", "th"} and self.row is not None:
            self.cell = ["", ""]
            self.row.append(self.cell)
        elif tag == "a" and self.cell is not None:
            self.cell[1] = dict(attrs).get("href") or ""

    def handle_data(self, data):
        if self.cell is not None:
            self.cell[0] += data

    def handle_endtag(self, tag):
        if self.table is not None and (tag == "tbody" or (tag == "table" and self.table.insert_at < 0)):
            line, column = self.getpos()
            self.table.insert_at = self.line_starts[line - 1] + column
        if tag in {"td", "th", "tr", "table"}:
            self.cell = None
        if tag in {"tr", "table"}:
            self.row = None
        if tag == "table":
            self.table = None


def markdown_tables(description):
    rows = []
    offset = 0
    for source_line in [*description.splitlines(keepends=True), ""]:
        line = source_line.strip()
        if line.count("|") >= 2 and line.startswith("|"):
            row = []
            for value in line.removeprefix("|").removesuffix("|").split("|"):
                match = MARKDOWN_LINK.fullmatch(value.strip())
                text, link = match.groups() if match else (value.strip(), "")
                row.append((html.unescape(text), html.unescape(link)))
            rows.append(row)
        elif rows:
            yield DescriptionTable(rows, offset)
            rows = []
        offset += len(source_line)


def cell_text(value):
    value = value.strip()
    if value.startswith("`") and value.endswith("`"):
        return value.strip("`").strip()
    if value.startswith("<https://") and value.endswith(">"):
        return value[1:-1]
    return value


def gitlab_path(url):
    parts = urlsplit(url)
    host = settings().gitlab_host
    if parts.scheme != "https" or parts.netloc.lower() != host:
        raise ValueError(f"请填写 {host} 的 HTTPS 链接。")
    return unquote(parts.path).strip("/")


def branch_target(row):
    (application, _), (repository, repository_link), (branch, branch_link) = row
    project = gitlab_path(repository_link or cell_text(repository)).removesuffix(".git")
    if not PROJECT_PATH.fullmatch(project) or any(part in {".", "..", "-"} for part in project.split("/")):
        raise ValueError("请填写包含命名空间及仓库名的 GitLab 仓库链接。")

    branch = cell_text(branch)
    if branch_link or branch.startswith("https://"):
        path = gitlab_path(branch_link or branch)
        prefix = f"{project}/-/tree/"
        if not path.startswith(prefix):
            raise ValueError("测试分支链接与登记的仓库不一致，请核对仓库和分支链接。")
        linked_branch = path[len(prefix):]
        if branch_link and branch not in (branch_link, linked_branch):
            raise ValueError("测试分支名与链接不一致，请核对实际分支名。")
        branch = linked_branch
    if not BRANCH_NAME.fullmatch(branch):
        raise ValueError("请填写实际的目标 test 分支名或分支链接。")
    return BranchTarget(cell_text(application), project, branch)


def registration_target(application, link, branch=None):
    application = application.strip()
    if (not application or application != cell_text(application) or len(application.splitlines()) != 1
            or re.fullmatch(r":?-+:?", application)):
        raise ValueError("请填写单行应用名。")
    if branch is None:
        project, marker, _ = gitlab_path(link).partition("/-/tree/")
        if not marker:
            raise ValueError(f"应用 {application} 请提供 GitLab 分支链接，或提供仓库链接和分支名。")
        repository = f"https://{settings().gitlab_host}/{project}"
        branch = link
    else:
        repository = link
    return branch_target(((application, ""), (repository, ""), (branch, "")))


def branch_tables(description):
    if not isinstance(description, str):
        raise ValueError("无法读取迭代描述的分支表，请核对云效中的登记格式。")
    for table in [*markdown_tables(description), *HtmlTables(description).tables]:
        if not table.rows:
            continue
        header = ["".join(cell_text(value).casefold().split()) for value, _ in table.rows[0]]
        if len(header) == len(HEADERS) and all(value in names for value, names in zip(header, HEADERS)):
            yield table


def application_rows(tables):
    rows = {}
    for table in tables:
        for row in table.rows[1:]:
            application = cell_text(row[0][0]) if row else ""
            if application and not re.fullmatch(r":?-+:?", application):
                rows.setdefault(application.casefold(), []).append(row)
    return rows


def registered_target(application, matches):
    if len(matches) != 1 or len(matches[0]) != len(HEADERS):
        raise ValueError(f"应用 {application} 的分支登记应为唯一一行，包含应用、仓库和分支三列。")
    try:
        return branch_target(matches[0])
    except ValueError as error:
        raise ValueError(f"应用 {application} 的分支登记有误。{error}") from error


def select_branches(description, applications=None):
    tables = list(branch_tables(description))
    if not tables:
        raise ValueError("迭代描述缺少「本轮测试分支」表。请登记应用、GitLab 仓库链接和目标 test 分支。")

    rows = application_rows(tables)
    requested = {name.strip().casefold(): name.strip() for name in applications} if applications else {
        key: cell_text(matches[0][0][0]) for key, matches in rows.items()
    }
    missing = [name for key, name in requested.items() if key not in rows]
    if missing:
        raise ValueError(f"迭代尚未登记应用 {'、'.join(missing)} 的 test 分支。")

    return [registered_target(name, rows[key]) for key, name in requested.items()]


def markdown_cell(value):
    return html.escape(value, quote=False).replace("|", "&#124;").replace("[", "&#91;").replace("]", "&#93;")


def table_rows(targets, rich_text):
    for target in targets:
        values = (target.application, target.repository_url, target.branch)
        if rich_text:
            yield "<tr>" + "".join(f"<td>{html.escape(value)}</td>" for value in values) + "</tr>"
        else:
            yield "|" + "|".join(markdown_cell(value) for value in values) + "|"


def extend_branch_table(description, targets):
    """Insert newly registered apps while preserving the original description text."""
    tables = list(branch_tables(description))
    rows = application_rows(tables)
    additions = []
    for target in targets:
        matches = rows.get(target.application.casefold())
        if not matches:
            additions.append(target)
            continue
        existing = registered_target(target.application, matches)
        if (existing.project, existing.branch) != (target.project, target.branch):
            raise ValueError(f"应用 {target.application} 已登记为 {existing.project}@{existing.branch}，请核对本轮目标。")
    if not additions:
        return description

    if tables:
        table = tables[0]
        if table.insert_at < 0:
            raise ValueError("迭代描述中的分支表缺少结束标签，请修正该表后补登记。")
        before, after = description[:table.insert_at], description[table.insert_at:]
        content = "\n".join(table_rows(additions, table.rich_text))
        separator = "" if not before or before.endswith("\n") else "\n"
        return before + separator + content + "\n" + after

    rich_text = bool(re.search(r"<(?:p|div|table|ul|ol|h[1-6])\b", description, re.IGNORECASE))
    content = "\n".join(table_rows(additions, rich_text))
    if rich_text:
        headers = "".join(f"<th>{column}</th>" for column in TABLE_COLUMNS)
        table = f"<h2>本轮测试分支</h2>\n<table><thead><tr>{headers}</tr></thead><tbody>\n{content}\n</tbody></table>"
    else:
        header = "|" + "|".join(TABLE_COLUMNS) + "|"
        table = f"## 本轮测试分支\n\n{header}\n|---|---|---|\n{content}"
    return description + ("\n\n" if description else "") + table
