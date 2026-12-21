"""Exchange JSON without forwarding authenticated requests to a redirect target."""
import json
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener


class DirectRequests(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def get_json(url, service, header, value, token):
    return _request_json(url, service, header, value, token)


def post_json(url, service, header, value, token, payload):
    return _request_json(url, service, header, value, token, payload=payload)[0]


def _request_json(url, service, header, value, token, *, payload=None):
    headers = {"Accept": "application/json"}
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = Request(url, headers=headers, data=data)
    request.add_unredirected_header(header, value)
    try:
        with build_opener(DirectRequests()).open(request, timeout=15) as response:
            data = json.load(response)
            next_page = response.headers.get("X-Next-Page")
    except HTTPError as error:
        if payload is not None:
            raise RuntimeError(f"{service} 写入返回 HTTP {error.code}，请核对已有 MR 和 API 写入权限。") from None
        raise RuntimeError(f"{service} 返回 HTTP {error.code}，请核对实例地址、Token 和读取权限。") from None
    except (URLError, OSError, HTTPException):
        raise RuntimeError(f"无法连接 {service}，请检查网络和 HTTPS 配置。") from None
    except ValueError:
        raise RuntimeError(f"{service} 响应不是有效 JSON，请检查实例地址。") from None
    # A misconfigured endpoint may echo request headers in otherwise valid JSON.
    encoded = json.dumps(data, ensure_ascii=False)
    if token in encoded or value in encoded:
        raise RuntimeError(f"{service} 返回了敏感信息，已停止显示。")
    return data, next_page
