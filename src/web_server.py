"""Local Web application for CS2 Float Master."""

from __future__ import annotations

import argparse
import errno
import json
import mimetypes
import secrets
import socket
import sys
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Lock
from typing import Any, Callable, Optional, Sequence
from urllib.parse import parse_qs, urlparse

from buff_auto_buy.browser_cookie import capture_buff_cookie, open_buff_verification
from buff_auto_buy.recipe_service import RecipeService, search_recipe_targets
from buff_auto_buy.service import BuffVerificationRequired, BuyerService
from buff_auto_buy.store import Store
from scripts import update_skin_ranges

from .app_config import PROJECT_DIR
from .buff_recipe_history import RecipeHistory
from .float_calculator import SearchCancelled
from .gc_bridge import GCBridge
from .live_special import resolve_gc_inventory, search_live, validate_live_target
from .skin_range_db import TRACKED, SkinRangeDatabase, skin_variant
from .tradeup import calculate_contract, resolve_inputs, validate_contract


WEB_DIR = PROJECT_DIR / "web"
PAGES = {"/", "/special", "/steam", "/buff", "/buff/records", "/database", "/contract"}


class WebApplication:
    def __init__(self, database: Optional[SkinRangeDatabase] = None) -> None:
        self.database = database if database is not None else SkinRangeDatabase()
        self._searches: dict[str, Event] = {}
        self._searches_lock = Lock()
        self._gc = GCBridge()
        self._gc_plans: dict[str, tuple[float, dict[str, Any]]] = {}
        self._gc_plans_lock = Lock()
        self._database_lock = Lock()
        self.buyer = BuyerService(Store(PROJECT_DIR / "data" / "private" / "buff_recipes.db"))
        self.recipes = RecipeService(self.buyer)
        self.recipe_history = RecipeHistory(self)
        self._cookie_capture_lock = Lock()

    def meta(self) -> dict[str, Any]:
        payload = self.database.payload
        return {
            "updated_utc": self.database.updated_utc,
            "skin_count": payload.get("skin_count", len(self.database)),
            "collection_count": len(self.database.collections),
            "case_count": len(self.database.cases),
            "schema_version": self.database.schema_version,
        }

    def search_skins(self, query: str, limit: int) -> dict[str, Any]:
        # 同名的相位刀具不影响枪械合成；搜索框按规范名称去重，保持结果清晰。
        unique: dict[str, dict[str, Any]] = {}
        variant = TRACKED if skin_variant(query) == TRACKED else "普通"
        for skin in self.database.search_skins(query, limit=None):
            unique.setdefault(skin.name.casefold(), skin.public_dict(variant))
            if len(unique) >= limit:
                break
        return {"items": list(unique.values()), "query": query}

    def catalog_groups(self, kind: str, query: str) -> dict[str, Any]:
        values = self.database.collections if kind == "collections" else self.database.cases
        query_key = query.strip().casefold()
        items = []
        for value in values:
            if query_key and query_key not in str(value.get("name") or "").casefold():
                continue
            items.append(
                {
                    "id": value.get("id"),
                    "name": value.get("name"),
                    "image": value.get("image"),
                    "date": value.get("release_date") or value.get("first_sale_date"),
                    "skin_count": len(value.get("skin_ids", [])),
                }
            )
        return {"kind": kind, "items": items, "total": len(items)}

    def catalog_group(self, kind: str, group_id: str) -> dict[str, Any]:
        value = (
            self.database.collection(group_id)
            if kind == "collections"
            else self.database.case(group_id)
        )
        if value is None:
            raise ValueError("找不到指定的收藏品或武器箱")
        return {
            "kind": kind,
            "group": value,
            "skins": [skin.public_dict() for skin in self.database.skins_for_ids(value.get("skin_ids", []))],
        }

    def contract(self, payload: dict[str, Any]) -> dict[str, Any]:
        entries = payload.get("items")
        if not isinstance(entries, list):
            raise ValueError("items 必须是皮肤数组")
        return calculate_contract(resolve_inputs(entries, self.database), self.database)

    def prepare_gc(self, payload: dict[str, Any]) -> dict[str, Any]:
        items = payload.get("items")
        if not isinstance(items, list) or len(items) != 10:
            raise ValueError("必须提供完整的 10 件组合")
        entries = []
        asset_ids = []
        casket_ids = []
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("组合物品格式不正确")
            asset_id = str(item.get("asset_id") or "").strip()
            if asset_id and not asset_id.isdecimal():
                raise ValueError("组合中的物品 ID 格式不正确")
            asset_ids.append(asset_id)
            casket_id = str(item.get("casket_id") or "").strip()
            if casket_id and (not casket_id.isdecimal() or not asset_id):
                raise ValueError("库存组件饰品必须有有效的组件 ID 和物品 ID")
            casket_ids.append(casket_id)
            variant = str(item.get("variant") or "普通")
            if variant not in {"普通", "纪念品", "StatTrak™"}:
                raise ValueError("组合皮肤类型不正确")
            prefix = "" if variant == "普通" else f"{variant} "
            entries.append({"name": prefix + str(item.get("name") or ""), "wear": item.get("wear")})
        provided_ids = [asset_id for asset_id in asset_ids if asset_id]
        if len(set(provided_ids)) != len(provided_ids):
            raise ValueError("组合中的物品 ID 重复")
        resolved = resolve_inputs(entries, self.database)
        for value, asset_id in zip(resolved, asset_ids):
            if not asset_id and (value.skin.def_index is None or value.skin.paint_index is None):
                raise ValueError(f"皮肤“{value.skin.name}”缺少 GC 编号，暂无法从实时库存自动匹配")
        rank, _ = validate_contract(resolved)
        if rank not in range(5):
            raise ValueError("当前 GC 执行只支持标准 10 合 1")
        calculate_contract(resolved, self.database)
        recipe = rank + (10 if resolved[0].variant == "StatTrak™" else 0)
        token = secrets.token_urlsafe(24)
        plan = {
            "items": [
                {
                    "asset_id": asset_id,
                    "wear": value.wear_text,
                    "def_index": value.skin.def_index,
                    "paint_index": value.skin.paint_index,
                    "variant": value.variant,
                    "casket_id": casket_id,
                }
                for asset_id, casket_id, value in zip(asset_ids, casket_ids, resolved)
            ],
            "recipe": recipe,
        }
        expected_id = str(payload.get("expected_steam_id") or "")
        if expected_id:
            if not expected_id.isdecimal():
                raise ValueError("Steam 账号 ID 格式不正确")
            plan["expected_steam_id"] = expected_id
        with self._gc_plans_lock:
            now = time.monotonic()
            self._gc_plans = {key: value for key, value in self._gc_plans.items() if now - value[0] < 3600}
            self._gc_plans[token] = (now, plan)
        return {"token": token, "recipe": recipe}

    def special_one(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.run_special(payload, max_groups=1)

    def run_special(self, payload: dict[str, Any], *, max_groups: int | None = None) -> dict[str, Any]:
        search_id = str(payload.get("search_id") or "").strip()
        if not search_id:
            raise ValueError("搜索缺少 search_id")
        cancelled = Event()
        with self._searches_lock:
            if search_id in self._searches:
                raise ValueError("该搜索已在运行")
            self._searches[search_id] = cancelled
        try:
            try:
                return self.special_live(payload, max_groups=max_groups, should_stop=cancelled.is_set)
            except SearchCancelled:
                return {"cancelled": True}
        finally:
            with self._searches_lock:
                self._searches.pop(search_id, None)

    def stop_search(self, search_id: object) -> dict[str, bool]:
        key = str(search_id or "").strip()
        if not key:
            raise ValueError("搜索缺少 search_id")
        with self._searches_lock:
            search = self._searches.get(key)
            if search is None:
                return {"stopped": False}
            search.set()
            return {"stopped": True}

    def gc_status(self) -> dict[str, Any]:
        return self._gc.request("/status")

    def special_live(self, payload: dict[str, Any], max_groups: int | None = None,
                     should_stop: Callable[[], bool] | None = None) -> dict[str, Any]:
        expected = str(payload.get("steam_id") or "")
        if not expected.isdecimal():
            raise ValueError("请选择已连接的 Steam 仓库账号")
        validate_live_target(self.database,
                             target_skin_value=str(payload.get("target_skin") or ""),
                             target_float_value=payload.get("target_float"),
                             precision_value=payload.get("precision"))
        status = self.gc_status()
        if not status.get("ready") or status.get("steam_id") != expected:
            raise ValueError("请先连接所选 Steam 仓库账号，等待 GC 就绪")
        snapshot = self._gc.request("/inventory", {"expected_steam_id": expected})
        inputs = resolve_gc_inventory(snapshot["items"], self.database)
        result = search_live(inputs, self.database,
                             target_skin_value=str(payload.get("target_skin") or ""),
                             target_float_value=payload.get("target_float"),
                             precision_value=payload.get("precision"),
                             target_variant=payload.get("target_variant"),
                             max_groups=max_groups, should_stop=should_stop)
        result["steam_id"] = expected
        result["account_name"] = snapshot.get("account_name")
        result["excluded_trade_protected"] = int(snapshot.get("excluded_trade_protected") or 0)
        result["storage_unit_count"] = int(snapshot.get("storage_unit_count") or 0)
        result["stored_item_count"] = int(snapshot.get("stored_item_count") or 0)
        sources = {str(item["id"]): item for item in snapshot["items"]}
        for group in result["groups"]:
            for item in group["items"]:
                source = sources[item["asset_id"]]
                item["casket_id"] = str(source.get("casket_id") or "")
                item["casket_name"] = str(source.get("casket_name") or "")
            group["stored_item_count"] = sum(bool(item["casket_id"]) for item in group["items"])
            group["gc_plan_token"] = self.prepare_gc({"items": group["items"], "expected_steam_id": expected})["token"]
        return result

    def update_database(self) -> dict[str, Any]:
        if not self._database_lock.acquire(blocking=False):
            raise ValueError("数据库正在更新中")
        try:
            if update_skin_ranges.main() != 0:
                raise ValueError("数据库更新失败，请查看程序窗口中的错误")
            self.database = SkinRangeDatabase()
            return self.meta()
        finally:
            self._database_lock.release()

    def gc_login(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._gc.request("/login", {
            "account_name": str(payload.get("account_name") or ""),
            "password": str(payload.get("password") or ""),
            "remember": bool(payload.get("remember")),
        })

    def gc_guard(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._gc.request("/guard", {"code": str(payload.get("code") or "")})

    def gc_logout(self) -> dict[str, Any]:
        return self._gc.request("/logout", {})

    def gc_switch(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._gc.request("/switch", {"key": str(payload.get("key") or "")})

    def _gc_plan(self, token: object) -> dict[str, Any]:
        key = str(token or "")
        with self._gc_plans_lock:
            stored = self._gc_plans.get(key)
            if stored is None or time.monotonic() - stored[0] >= 3600:
                self._gc_plans.pop(key, None)
                raise ValueError("组合执行凭据已失效，请重新计算")
            return stored[1]

    def gc_verify(self, token: object) -> dict[str, Any]:
        return self._gc.request("/verify", self._gc_plan(token))

    def gc_execute(
        self, token: object, expected_steam_id: object = "", matched_item_ids: object = None,
        *, before_submit: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        key = str(token or "")
        plan = self._gc_plan(key)
        execution_plan = plan
        if matched_item_ids is not None:
            if (
                not isinstance(matched_item_ids, list)
                or len(matched_item_ids) != 10
                or any(not str(item).isdecimal() for item in matched_item_ids)
                or len({str(item) for item in matched_item_ids}) != 10
            ):
                raise ValueError("确认的物品 ID 列表不正确，请重新核对")
            execution_plan = {
                **plan,
                "items": [
                    {**item, "asset_id": str(asset_id)}
                    for item, asset_id in zip(plan["items"], matched_item_ids)
                ],
            }
        expected_id = str(expected_steam_id or "")
        plan_account = str(plan.get("expected_steam_id") or "")
        if expected_id and plan_account and expected_id != plan_account:
            raise ValueError("当前 Steam 账号与计算时不一致，请重新计算")
        expected_id = expected_id or plan_account
        verified = self._gc.request("/verify", execution_plan)
        if expected_id and verified.get("steam_id") != expected_id:
            raise ValueError("当前 Steam 账号与确认时不一致，请重新核对")
        with self._gc_plans_lock:
            if key not in self._gc_plans:
                raise ValueError("这组饰品的汰换请求已提交，请检查库存")
            if before_submit is not None:
                before_submit()
            self._gc_plans.pop(key, None)
        result = self._gc.request("/execute", {**execution_plan, "expected_steam_id": expected_id})
        known_skins = {
            (skin.def_index, skin.paint_index): skin
            for skin in self.database.skins
            if skin.def_index is not None and skin.paint_index is not None
        }
        descriptions = []
        details = {str(item.get("id")): item for item in result.get("gained_items", []) if isinstance(item, dict)}
        for asset_id in result.get("gained_item_ids", []):
            item = details.get(str(asset_id), {})
            skin = known_skins.get((item.get("def_index"), item.get("paint_index")))
            variant = "StatTrak™ " if item.get("stattrak") else "纪念品 " if item.get("quality") == 12 else ""
            if skin:
                name = variant + skin.name
            elif item.get("def_index") is None:
                name = "名称尚未同步"
            else:
                name = "数据库中未识别的皮肤"
            descriptions.append({
                "id": str(asset_id),
                "name": name,
                "wear": item.get("wear"),
                "skin_id": skin.id if skin else None,
                "def_index": item.get("def_index"),
                "paint_index": item.get("paint_index"),
            })
        result["gained_items"] = descriptions
        return result

    def capture_buff_session(self) -> dict:
        if not self._cookie_capture_lock.acquire(blocking=False):
            raise ValueError("已有 Edge 窗口正在等待 BUFF 登录")
        try:
            return self.recipes.save_cookie(capture_buff_cookie())
        finally:
            self._cookie_capture_lock.release()


class RequestHandler(BaseHTTPRequestHandler):
    server_version = "CS2FloatMaster"

    @property
    def app(self) -> WebApplication:
        return self.server.app

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        if not isinstance(code, int) or code >= 400:
            super().log_request(code, size)

    def log_message(self, format: str, *args: object) -> None:
        # A detached launcher's stderr can disappear before send_response writes the headers.
        if sys.stderr is None:
            return
        try:
            super().log_message(format, *args)
        except (OSError, ValueError):
            pass

    def send_content(self, content: bytes, kind: str, status: HTTPStatus = HTTPStatus.OK) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' https: data:; "
                         "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        try:
            self.end_headers()
            self.wfile.write(content)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            # A browser may cancel a pending request when switching pages.
            self.close_connection = True

    def send_json(self, value: Any, status: HTTPStatus = HTTPStatus.OK) -> None:
        content = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_content(content, "application/json; charset=utf-8", status)

    def check_local(self) -> None:
        host = self.headers.get("Host", "")
        if (self.client_address[0] != "127.0.0.1"
                or urlparse(f"http://{host}").hostname not in {"127.0.0.1", "localhost"}):
            raise PermissionError("应用仅支持本机访问")
        origin = self.headers.get("Origin")
        if origin and origin != f"http://{host}":
            raise PermissionError("请求来源与本地应用不匹配")

    def check_marker(self) -> None:
        if self.headers.get("X-Float-Master") != "1":
            raise PermissionError("请求缺少本机页面标记")

    def read_payload(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if not 0 < length <= 500_000:
            raise ValueError("请求内容为空或过大")
        value = json.loads(self.rfile.read(length).decode("utf-8"))
        if not isinstance(value, dict):
            raise ValueError("请求 JSON 必须是对象")
        return value

    def handle_error(self, error: Exception) -> None:
        status = HTTPStatus.FORBIDDEN if isinstance(error, PermissionError) else HTTPStatus.BAD_REQUEST
        if not isinstance(error, (ValueError, OSError, SearchCancelled)):
            self.log_error("操作异常 (%s)", type(error).__name__)
            status = HTTPStatus.INTERNAL_SERVER_ERROR
        message = str(error) if status != HTTPStatus.INTERNAL_SERVER_ERROR else "操作失败，请查看服务窗口"
        payload = {"error": message}
        if isinstance(error, BuffVerificationRequired):
            payload["code"] = "buff_steam_verification"
        self.send_json(payload, status)

    def serve_page(self, path: str) -> None:
        if path in PAGES:
            file = WEB_DIR / "index.html"
        elif path.startswith("/assets/"):
            folder = (WEB_DIR / "assets").resolve()
            file = (WEB_DIR / path.lstrip("/")).resolve()
            if not file.is_relative_to(folder):
                self.send_json({"error": "文件不存在"}, HTTPStatus.NOT_FOUND)
                return
        else:
            self.send_json({"error": "页面不存在"}, HTTPStatus.NOT_FOUND)
            return
        if not file.is_file():
            self.send_json({"error": "文件不存在"}, HTTPStatus.NOT_FOUND)
            return
        content_type = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
        if file.suffix in {".html", ".css", ".js", ".svg"}:
            content_type += "; charset=utf-8"
        self.send_content(file.read_bytes(), content_type)

    def do_GET(self) -> None:
        try:
            self.check_local()
            parsed = urlparse(self.path)
            query = {key: values[0] for key, values in parse_qs(parsed.query).items()}
            path = parsed.path
            if path == "/api/meta":
                self.send_json(self.app.meta())
            elif path == "/api/skins":
                limit = max(1, min(int(query.get("limit", "30")), 100))
                self.send_json(self.app.search_skins(query.get("q", ""), limit))
            elif path in {"/api/special/targets", "/api/contract/materials", "/api/buff/targets"}:
                search = query.get("q", "")
                limit = max(1, int(query["limit"])) if "limit" in query else None
                outputs = path != "/api/contract/materials"
                database = self.app.database
                if path == "/api/buff/targets":
                    items = search_recipe_targets(database, search, limit)
                else:
                    items = database.contract_suggestions(search, outputs=outputs, limit=limit)
                self.send_json({"items": items, "hint": database.contract_hint(search, outputs=outputs)})
            elif path in {"/api/catalog/groups", "/api/catalog/group"}:
                kind = query.get("kind", "collections")
                if kind not in {"collections", "cases"}:
                    raise ValueError("请选择收藏品或武器箱")
                data = (self.app.catalog_groups(kind, query.get("q", "")) if path.endswith("groups")
                        else self.app.catalog_group(kind, query.get("id", "")))
                self.send_json(data)
            elif path in {"/api/gc/status", "/api/buff/session", "/api/buff/records"}:
                self.check_marker()
                action = {
                    "/api/gc/status": self.app.gc_status,
                    "/api/buff/session": self.app.recipes.status,
                    "/api/buff/records": lambda: {"items": self.app.buyer.store.recipe_history()},
                }[path]
                self.send_json(action())
            else:
                self.serve_page(path)
        except Exception as error:
            self.handle_error(error)

    def do_POST(self) -> None:
        try:
            self.check_local()
            self.check_marker()
            path = urlparse(self.path).path
            payload = self.read_payload()
            self.dispatch_post(path, payload)
        except Exception as error:
            self.handle_error(error)

    def dispatch_post(self, path: str, payload: dict[str, Any]) -> None:
        app = self.app
        recipes = app.recipes

        def field(key: str) -> str:
            return str(payload.get(key) or "")

        def select_receiver() -> dict:
            recipes.select_receiver(field("receiver"))
            return recipes.status()

        actions = {
            "/api/contract": lambda: app.contract(payload),
            "/api/special": lambda: app.run_special(payload),
            "/api/special-one": lambda: app.special_one(payload),
            "/api/special/stop": lambda: app.stop_search(payload.get("search_id")),
            "/api/gc/login": lambda: app.gc_login(payload),
            "/api/gc/guard": lambda: app.gc_guard(payload),
            "/api/gc/logout": app.gc_logout,
            "/api/gc/switch": lambda: app.gc_switch(payload),
            "/api/gc/verify": lambda: app.gc_verify(payload.get("token")),
            "/api/gc/execute": lambda: app.gc_execute(
                payload.get("token"), payload.get("expected_steam_id"), payload.get("matched_item_ids")),
            "/api/database/update": app.update_database,
            "/api/buff/session/refresh": lambda: recipes.refresh_receivers(force=payload.get("force") is True),
            "/api/buff/session/cookie": lambda: recipes.save_cookie(field("cookie")),
            "/api/buff/session/edge": app.capture_buff_session,
            "/api/buff/session/verification": open_buff_verification,
            "/api/buff/session/delete": recipes.delete_cookie,
            "/api/buff/receiver": select_receiver,
            "/api/buff/search": lambda: recipes.search(
                app.database, field("name"), field("wear"), field("precision"), repair=payload.get("repair") is True),
            "/api/buff/stop": lambda: {"stopped": recipes.stop()},
            "/api/buff/prepare": lambda: recipes.prepare(field("id"), field("receiver")),
            "/api/buff/purchase": lambda: recipes.purchase(field("token"), pay_methods=payload.get("pay_methods")),
            "/api/buff/payment/recheck": lambda: recipes.recheck_purchase(
                record_id=field("record_id"), order_id=field("order_id"), bill_id=field("bill_id"),
                confirmed_absent=payload.get("confirmed_absent") is True),
            "/api/buff/records/delete": lambda: app.buyer.store.delete_recipe_record(field("id")),
            "/api/buff/records/prepare": lambda: app.recipe_history.prepare(field("id")),
            "/api/buff/records/execute": lambda: app.recipe_history.execute(field("token")),
        }
        action = actions.get(path)
        if action is None:
            self.send_json({"error": "API 不存在"}, HTTPStatus.NOT_FOUND)
            return
        result = action()
        self.send_json({"ok": True} if result is None else result)


class FloatServer(ThreadingHTTPServer):
    allow_reuse_address = not hasattr(socket, "SO_EXCLUSIVEADDRUSE")

    def __init__(self, address: tuple[str, int], app: WebApplication) -> None:
        super().__init__(address, RequestHandler)
        self.app = app

    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            # Windows allows overlapping listeners with SO_REUSEADDR.
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8776)
    parser.add_argument("--open-browser", action="store_true")
    args = parser.parse_args(argv)
    app = WebApplication()
    try:
        if not app.database.has_catalog:
            raise ValueError("找不到皮肤目录，请运行 python -m scripts.update_skin_ranges")
        with FloatServer(("127.0.0.1", args.port), app) as server:
            url = f"http://127.0.0.1:{server.server_port}"
            print(f"CS2 Float Master 已启动 · {url}", flush=True)
            if args.open_browser:
                webbrowser.open(url)
            server.serve_forever()
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError) as error:
        if isinstance(error, OSError) and (
            error.errno == errno.EADDRINUSE or getattr(error, "winerror", None) in {10013, 10048}
        ):
            parser.exit(1, f"无法监听端口 {args.port}。如果工作台已打开，可以继续使用现有窗口。"
                        "如需启动另一实例，请用 .\\start.ps1 -Port 指定空闲端口。\n")
        parser.exit(1, f"启动失败 · {error}\n")
    finally:
        app._gc.close()
        app.buyer.store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
