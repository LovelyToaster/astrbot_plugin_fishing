"""从命令行查询和提交钓鱼后台运营变更。"""

import argparse
import json
import os
import re
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


RESOURCES = {"events": "events", "fish": "fish", "pools": "gacha/pools", "zones": "zones"}
CHANGE_ID = re.compile(r"[0-9a-f]{32}")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def make_request(base_url, token, path, method="GET", payload=None):
    origin = urlsplit(base_url)
    local = origin.hostname in {"localhost", "127.0.0.1", "::1"}
    if (
        not origin.hostname or origin.username is not None or origin.password is not None
        or origin.path not in ("", "/") or origin.query or origin.fragment
        or (origin.scheme != "https" and not (origin.scheme == "http" and local))
    ):
        raise ValueError("服务地址需要为 HTTPS 源地址，或 SSH 隧道映射的本机 HTTP 地址。")
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    body = None
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = Request(
        f"{base_url.rstrip('/')}/admin/api/v1/{path}",
        data=body, headers=headers, method=method,
    )
    with build_opener(NoRedirect()).open(request, timeout=45) as response:
        return json.load(response)


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=os.getenv("FISHING_ADMIN_API_URL", "http://127.0.0.1:7777"))
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("health", help="检查 API 与当前令牌权限")
    listing = commands.add_parser("list", help="搜索数据对象")
    listing.add_argument("resource", choices=RESOURCES)
    listing.add_argument("--q", default="")
    listing.add_argument("--limit", type=int, default=50)
    listing.add_argument("--offset", type=int, default=0)
    detail = commands.add_parser("get", help="读取业务对象详情")
    detail.add_argument("resource", choices=("events", "fish", "pools"))
    detail.add_argument("target_id", type=int)
    preview = commands.add_parser("preview", help="从 JSON 文件或标准输入读取变更提案")
    preview.add_argument("file", help="JSON 文件名，使用 - 从标准输入读取")
    for name, help_text in (("apply", "提交已预览的变更"), ("change", "读取预览或已提交回执")):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("change_id")
    return parser.parse_args(argv)


def execute(args, token):
    if args.command == "health":
        return make_request(args.url, token, "health")
    if args.command == "list":
        query = urlencode({"q": args.q, "limit": args.limit, "offset": args.offset})
        return make_request(args.url, token, f"{RESOURCES[args.resource]}?{query}")
    if args.command == "get":
        return make_request(args.url, token, f"{RESOURCES[args.resource]}/{args.target_id}")
    if args.command == "preview":
        content = sys.stdin.read() if args.file == "-" else Path(args.file).read_text(encoding="utf-8-sig")
        payload = json.loads(content)
        if not isinstance(payload, dict):
            raise ValueError("预览文件需要包含一个 JSON 对象。")
        return make_request(args.url, token, "changes/preview", "POST", payload)
    if not CHANGE_ID.fullmatch(args.change_id):
        raise ValueError("无效的变更 ID。")
    path = f"changes/{args.change_id}"
    if args.command == "apply":
        return make_request(args.url, token, path + "/apply", "POST")
    return make_request(args.url, token, path)


def main(argv=None):
    args = parse_args(argv)
    token = os.getenv("FISHING_ADMIN_API_TOKEN")
    if not token:
        print("请设置 FISHING_ADMIN_API_TOKEN。", file=sys.stderr)
        return 2
    try:
        print(json.dumps(execute(args, token), ensure_ascii=False, indent=2))
        return 0
    except HTTPError as error:
        with error:
            try:
                payload = json.load(error)
            except (ValueError, UnicodeError):
                payload = {"error": {"code": "http_error", "message": f"HTTP {error.code}"}}
        print(json.dumps(payload, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1
    except (OSError, ValueError, URLError) as error:
        print(str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
