"""Call GitLab v4 with the desktop token bound to one HTTPS host."""
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

from .service_http import get_json, post_json
from .settings import HOSTNAME


def _check_account(host, token):
    if not HOSTNAME.fullmatch(host) or not token or not token.isascii() or not token.isprintable():
        raise RuntimeError("请检查 GitLab 主机名和个人令牌。")


def create_merge_request(host, token, project, payload):
    _check_account(host, token)
    url = f"https://{host}/api/v4/projects/{quote(project, safe='')}/merge_requests"
    return post_json(url, "GitLab", "PRIVATE-TOKEN", token, token, payload)


def read(host, token, endpoint, *, paginate=False):
    _check_account(host, token)
    path = urlsplit(endpoint)
    if (path.scheme or path.netloc or path.fragment or path.path.startswith("/")
            or any(part in ("", ".", "..") for part in path.path.split("/"))):
        raise RuntimeError("无效的 GitLab API 路径。")
    url = f"https://{host}/api/v4/{path.path}"
    params = dict(parse_qsl(path.query, keep_blank_values=True))
    records = []
    for page in range(1, 101):
        if paginate:
            params.update(page=page, per_page=100)
        suffix = "?" + urlencode(params) if params else ""
        data, following = get_json(url + suffix, "GitLab", "PRIVATE-TOKEN", token, token)
        if not paginate:
            return data
        if not isinstance(data, list):
            raise RuntimeError("GitLab 未返回有效的列表。")
        records.extend(data)
        # Only advance within the original endpoint, never follow a server-supplied URL.
        if following == "" or (following is None and len(data) < 100):
            return records
        if following is not None and following != str(page + 1):
            raise RuntimeError("GitLab 返回的分页信息不正确。")
    raise RuntimeError("GitLab 结果超过分页上限，请缩小查询范围。")
