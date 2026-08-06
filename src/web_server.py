"""零第三方依赖的本地 WebUI 服务与 JSON API。"""

from __future__ import annotations

import argparse
import json
import mimetypes
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional, Sequence
from urllib.parse import parse_qs, urlparse

from .skin_range_db import SkinRangeDatabase
from .tradeup import (
    calculate_contract,
    exclude_inventory_entries,
    parse_inventory_text,
    resolve_inputs,
    search_special,
)


PROJECT_DIR = Path(__file__).resolve().parent.parent
WEB_DIR = PROJECT_DIR / "web"
PAGE_ALIASES = {
    "/": "index.html",
    "/special": "index.html",
    "/contract": "contract.html",
    "/database": "database.html",
}


class WebApplication:
    def __init__(self, database: Optional[SkinRangeDatabase] = None) -> None:
        self.database = database or SkinRangeDatabase()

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
        for skin in self.database.search_skins(query, limit=200):
            unique.setdefault(skin.name.casefold(), skin.public_dict())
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

    def special(self, payload: dict[str, Any]) -> dict[str, Any]:
        entries = parse_inventory_text(str(payload.get("inventory") or ""))
        excluded_keywords = tuple(str(payload.get("exclude_names") or "").split())
        kept_entries, excluded_entries = exclude_inventory_entries(entries, excluded_keywords)
        inputs = resolve_inputs(kept_entries, self.database)
        result = search_special(
            inputs,
            self.database,
            target_float_value=payload.get("target_float"),
            precision_value=payload.get("precision"),
            target_skin_value=payload.get("target_skin"),
            output_min_value=payload.get("output_min"),
            output_max_value=payload.get("output_max"),
        )
        result.update(
            {
                "input_count": len(entries),
                "included_count": len(kept_entries),
                "excluded_count": len(excluded_entries),
                "excluded_keywords": list(excluded_keywords),
            }
        )
        return result


class RequestHandler(BaseHTTPRequestHandler):
    server_version = "FloatWebUI/2.0"

    @property
    def app(self) -> WebApplication:
        return self.server.app  # type: ignore[attr-defined]

    def log_message(self, format_string: str, *args: object) -> None:
        print(f"[{self.log_date_time_string()}] {format_string % args}")

    def _json(self, payload: Any, status: HTTPStatus = HTTPStatus.OK) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _error(self, message: str, status: HTTPStatus = HTTPStatus.BAD_REQUEST) -> None:
        self._json({"error": message}, status)

    def _static(self, request_path: str) -> None:
        relative = PAGE_ALIASES.get(request_path, request_path.lstrip("/"))
        candidate = (WEB_DIR / relative).resolve()
        try:
            candidate.relative_to(WEB_DIR.resolve())
        except ValueError:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        if not candidate.is_file():
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        body = candidate.read_bytes()
        content_type, _ = mimetypes.guess_type(candidate.name)
        if candidate.suffix in {".html", ".css", ".js"}:
            content_type = f"{content_type or 'text/plain'}; charset=utf-8"
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type or "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        try:
            if parsed.path == "/api/meta":
                self._json(self.app.meta())
                return
            if parsed.path == "/api/skins":
                limit = int(query.get("limit", ["30"])[0])
                self._json(self.app.search_skins(query.get("q", [""])[0], max(1, min(limit, 100))))
                return
            if parsed.path == "/api/catalog/groups":
                kind = query.get("kind", ["collections"])[0]
                if kind not in {"collections", "cases"}:
                    raise ValueError("kind 只能是 collections 或 cases")
                self._json(self.app.catalog_groups(kind, query.get("q", [""])[0]))
                return
            if parsed.path == "/api/catalog/group":
                kind = query.get("kind", ["collections"])[0]
                if kind not in {"collections", "cases"}:
                    raise ValueError("kind 只能是 collections 或 cases")
                self._json(self.app.catalog_group(kind, query.get("id", [""])[0]))
                return
            if parsed.path.startswith("/api/"):
                self._error("API 不存在", HTTPStatus.NOT_FOUND)
                return
            self._static(parsed.path)
        except (OSError, ValueError) as exc:
            self._error(str(exc))

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 2_000_000:
                raise ValueError("请求内容为空或过大")
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("请求 JSON 必须是对象")
            if parsed.path == "/api/contract":
                self._json(self.app.contract(payload))
                return
            if parsed.path == "/api/special":
                self._json(self.app.special(payload))
                return
            self._error("API 不存在", HTTPStatus.NOT_FOUND)
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
            self._error(str(exc))


class FloatServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], app: WebApplication) -> None:
        super().__init__(address, RequestHandler)
        self.app = app


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args(argv)
    try:
        app = WebApplication()
        if not app.database.has_catalog:
            raise ValueError("当前数据库还是旧格式，请先运行 scripts/update_database.ps1")
        server = FloatServer((args.host, args.port), app)
        print(f"CS2 磨损合成 WebUI 已启动：http://{args.host}:{args.port}")
        print("按 Ctrl+C 停止服务。")
        server.serve_forever()
        return 0
    except KeyboardInterrupt:
        print("\n服务已停止。")
        return 0
    except (OSError, ValueError) as exc:
        print(f"启动失败: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
