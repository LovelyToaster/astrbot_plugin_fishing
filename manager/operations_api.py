"""供运营工具使用的 Quart JSON 接口。"""

import json
import secrets

from astrbot.api import logger
from quart import Blueprint, current_app, g, jsonify, request
from quart.utils import run_sync

if "." in __package__:
    from ..core.database.connections import close_thread_connections
    from ..core.services.admin_operations_service import OPERATION_SCOPES, OperationsError
else:
    from core.database.connections import close_thread_connections
    from core.services.admin_operations_service import OPERATION_SCOPES, OperationsError


PREFIX = "/admin/api/v1"
operations_bp = Blueprint("operations_api", __name__)
SCOPES = frozenset({"read", *OPERATION_SCOPES.values()})
MAX_BODY_BYTES = 64 * 1024


def load_operations_credentials(raw):
    if not raw:
        return {}
    try:
        credentials = json.loads(raw)
    except ValueError:
        raise ValueError("运营凭据配置需要有效的 JSON。") from None
    if not isinstance(credentials, dict):
        raise ValueError("运营凭据配置需要以主体名称为键。")
    result = {}
    tokens = set()
    for actor, entry in credentials.items():
        if not isinstance(entry, dict) or set(entry) != {"token", "scopes"}:
            raise ValueError("每个运营主体必须包含 token 和 scopes。")
        token, scopes = entry["token"], entry["scopes"]
        if not isinstance(token, str) or len(token) < 32 or not all(33 <= ord(ch) <= 126 for ch in token):
            raise ValueError("运营令牌需要至少 32 位可打印 ASCII 字符，且不能包含空格。")
        if token in tokens or not actor.strip() or len(actor) > 80:
            raise ValueError("运营主体名称无效，或令牌重复。")
        if not isinstance(scopes, list) or not scopes or any(
            not isinstance(scope, str) or scope not in SCOPES for scope in scopes
        ):
            raise ValueError("运营主体包含无效权限。")
        tokens.add(token)
        result[actor] = (token.encode("ascii"), frozenset(scopes))
    return result


def register_operations_api(app):
    app.register_blueprint(operations_bp, url_prefix=PREFIX)


def _error(status, code, message):
    return jsonify(error={"code": code, "message": message}), status


@operations_bp.before_request
async def authenticate():
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() == "bearer" and token:
        candidate = token.encode("utf-8")
        for actor, (expected, scopes) in current_app.config["ADMIN_OPERATIONS_CREDENTIALS"].items():
            if secrets.compare_digest(candidate, expected):
                g.operations_actor = actor
                g.operations_scopes = scopes
                return None
    response, status = _error(401, "unauthorized", "需要有效的运营令牌。")
    response.headers["WWW-Authenticate"] = "Bearer"
    return response, status


@operations_bp.after_request
async def prevent_caching(response):
    response.headers["Cache-Control"] = "no-store"
    return response


@operations_bp.errorhandler(OperationsError)
async def handle_operations_error(error):
    return _error(error.status, error.code, str(error))


@operations_bp.errorhandler(413)
async def handle_large_request(error):
    return _error(413, "body_too_large", "请求体超过 64 KiB。")


def _require_read():
    if "read" not in g.operations_scopes:
        raise OperationsError(403, "forbidden", "令牌缺少读取权限。")


def _invoke(service, method, args):
    try:
        return getattr(service, method)(*args)
    finally:
        close_thread_connections()


async def _run(method, *args):
    try:
        service = current_app.config["ADMIN_OPERATIONS_SERVICE"]
        return await run_sync(_invoke)(service, method, args)
    except OperationsError:
        raise
    except Exception:
        logger.error("运营 API 处理失败。", exc_info=True)
        raise OperationsError(500, "internal_error", "处理失败，请查询变更回执。") from None


@operations_bp.get("/health")
async def health():
    return jsonify(status="ready", actor=g.operations_actor, scopes=sorted(g.operations_scopes))


async def _list(resource):
    _require_read()
    try:
        limit = int(request.args.get("limit", "50"))
        offset = int(request.args.get("offset", "0"))
    except ValueError:
        limit, offset = 0, -1
    if not 1 <= limit <= 200 or offset < 0:
        raise OperationsError(422, "invalid_input", "limit 需要为 1 至 200，offset 需要大于等于 0。")
    query = request.args.get("q", "").strip().casefold()
    items = await _run("list_resources", resource)
    if query:
        items = [item for item in items if query in item["name"].casefold()]
    return jsonify(items=items[offset:offset + limit], total=len(items), limit=limit, offset=offset)


@operations_bp.get("/events")
@operations_bp.get("/fish")
@operations_bp.get("/zones")
@operations_bp.get("/gacha/pools")
async def list_resources():
    return await _list(request.path.rsplit("/", 1)[-1])


@operations_bp.get("/events/<int:target_id>")
@operations_bp.get("/fish/<int:target_id>")
@operations_bp.get("/gacha/pools/<int:target_id>")
async def detail(target_id):
    _require_read()
    resource = request.path.rsplit("/", 2)[-2]
    return jsonify(await _run("detail", resource, target_id))


@operations_bp.post("/changes/preview")
async def preview():
    if not request.is_json:
        return _error(415, "unsupported_media_type", "请求体需要使用 application/json。")
    if request.content_length is not None and request.content_length > MAX_BODY_BYTES:
        return _error(413, "body_too_large", "请求体超过 64 KiB。")
    # Quart 在无 Content-Length 时也会累加 Body 已收到的数据。
    if len(await request.get_data()) > MAX_BODY_BYTES:
        return _error(413, "body_too_large", "请求体超过 64 KiB。")
    payload = await request.get_json(silent=True)
    return jsonify(await _run("preview", g.operations_actor, g.operations_scopes, payload)), 201


@operations_bp.post("/changes/<change_id>/apply")
async def apply(change_id):
    return jsonify(await _run("apply", g.operations_actor, g.operations_scopes, change_id))


@operations_bp.get("/changes/<change_id>")
async def get_change(change_id):
    _require_read()
    return jsonify(await _run("get_change", g.operations_actor, change_id))
