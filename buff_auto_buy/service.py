"""低频监控、条件判定与可配置 HTTP 适配器。"""

from __future__ import annotations

import json
import threading
import time
import uuid
from dataclasses import dataclass
from base64 import b64encode
from email.utils import parsedate_to_datetime
from http.cookies import SimpleCookie
from io import BytesIO
from typing import Any
from urllib.parse import unquote, urlencode, urlsplit
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import segno

from .store import Store


SELL_ORDER_URL_TEMPLATE = (
    "https://buff.163.com/api/market/goods/sell_order?game=csgo"
    "&goods_id={goods_id}&page_num=1&sort_by=default&mode="
    "&allow_tradable_cooldown=1"
)
INVENTORY_URL_TEMPLATE = (
    "https://buff.163.com/api/market/steam_inventory?game=csgo&force=0"
    "&page_num=1&page_size=50&fold=false&search=&steamid={steam_id}&state=all"
)
BUY_PREVIEW_URL = "https://buff.163.com/api/market/goods/buy/preview"
BUY_URL = "https://buff.163.com/api/market/goods/buy"
BILL_ORDER_INFO_URL = "https://buff.163.com/api/market/bill_order/batch/info"
BILL_ORDER_PAY_URL = "https://buff.163.com/api/market/bill_order/page_pay"
ASK_SELLER_OFFER_URL = "https://buff.163.com/api/market/bill_order/ask_seller_to_send_offer"
BUFF_AVAILABLE_FUNDS_METHODS = (100, 87)


class BuffAuthenticationError(ValueError):
    """BUFF 明确要求重新登录。"""


class BuffRateLimitError(ValueError):
    """BUFF 已限制当前请求频率。"""

    def __init__(self, message: str, *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class BuffCandidateUnavailable(ValueError):
    """A single listing cannot be bought with BUFF funds."""


class BuffVerificationRequired(ValueError):
    """BUFF requires an interactive account verification before purchase."""

DEFAULT_CONFIG: dict[str, Any] = {
    "enabled": False,
    "dry_run": True,
    "poll_interval_seconds": 120,
    # 后台不再自行轮询；每次由管理页手动发起的一轮扫描最多提交 30 笔。
    "max_purchases_per_run": 30,
    "daily_spend_limit_cny": 1000,
    "inventory_limit": 900,
    "inventory_snapshot_max_age_minutes": 15,
    "targets": [],
    "groups": [],
    "api": {
        "listings_url_template": SELL_ORDER_URL_TEMPLATE,
        "listings_items_path": "data.items",
        "inventory_url_template": INVENTORY_URL_TEMPLATE,
        "inventory_count_path": "data.total_count",
        "fields": {
            "order_id": "id", "price": "price", "wear": "asset_info.paintwear",
            # 在售列表实际返回的支付渠道；`alipay` 即页面的“支持支付宝”标识。
            "payment_methods": "supported_pay_channels",
        },
        "buy_preview_url": BUY_PREVIEW_URL,
        "purchase_url": BUY_URL,
    },
}


def nested(value: Any, path: str) -> Any:
    current = value
    for part in path.split("."):
        if isinstance(current, dict):
            current = current.get(part)
        elif isinstance(current, list) and part.isdigit():
            current = current[int(part)]
        else:
            return None
    return current


def cents(value: Any) -> int:
    return round(float(value) * 100)


def cookie_value(cookie: str, name: str) -> str | None:
    """从 Cookie 字符串取得单个值；只供本地请求使用，绝不写入日志。"""

    for part in cookie.split(";"):
        key, separator, value = part.strip().partition("=")
        if separator and key == name:
            return unquote(value.strip().strip('"'))
    return None


def response_shape(payload: Any) -> str:
    """返回可写入日志的响应结构，不记录响应中的敏感值。"""

    if not isinstance(payload, dict):
        return f"响应类型={type(payload).__name__}"
    data = payload.get("data")
    if isinstance(data, dict):
        keys = ", ".join(sorted(str(key) for key in data)[:12]) or "无"
        return f"code={payload.get('code')!r}，data=dict，字段={keys}"
    return f"code={payload.get('code')!r}，data类型={type(data).__name__}"


@dataclass(frozen=True)
class Listing:
    order_id: str
    price_cents: int
    wear: float
    buff_funds_supported: bool | None = None


@dataclass(frozen=True)
class PurchasePlan:
    """一笔挂单预检返回的支付选项和对应下单参数。"""

    final_price_cents: int
    pay_method: int
    passback_params: str
    cdkey_id: str
    method_name: str = "BUFF可用资金"

    @property
    def uses_buff_funds(self) -> bool:
        return self.method_name.replace(" ", "") == "BUFF可用资金"


class BuffGateway:
    """只使用用户配置并已核验过的 BUFF JSON 请求，不猜测私有接口。"""

    def __init__(self, store: Store, config: dict[str, Any], *, request_interval: float = 1.0,
                 cookie_header: str | None = None) -> None:
        self.store, self.config = store, config
        # BUFF can rotate csrf_token while serving an authenticated request.
        # Keep the latest response cookies for the rest of this scan instead
        # of reusing the token that was copied into the management page.
        self._cookie_header = store.cookie() if cookie_header is None else cookie_header
        self._persist_cookies = cookie_header is None
        self._last_request_at = 0.0
        self._request_interval = request_interval

    def request_json(
        self,
        url: str,
        body: dict[str, Any] | None = None,
        *,
        referer: str | None = None,
    ) -> Any:
        cookie = self._cookie_header
        encoded = None if body is None else json.dumps(body).encode("utf-8")
        headers = {
            "Cookie": cookie,
            "Accept": "application/json, text/plain, */*",
            "User-Agent": "BUFF-Low-Frequency-Buyer/0.1 (local personal tool)",
        }
        if encoded:
            # BUFF 对会改变状态的请求校验 Cookie 中的 csrf_token。
            # Token 只在内存中随请求发送，不保存到配置或日志。
            csrf_token = cookie_value(cookie, "csrf_token")
            if not csrf_token:
                raise BuffAuthenticationError("Cookie 中缺少 csrf_token；请在“Cookie 与收货账号”中重新保存完整 Cookie。")
            headers.update({
                "Content-Type": "application/json",
                "Origin": "https://buff.163.com",
                "Referer": referer or "https://buff.163.com/",
                "X-CSRFToken": csrf_token,
                "X-Requested-With": "XMLHttpRequest",
            })
        request = Request(url, data=encoded, headers=headers, method="POST" if encoded else "GET")
        try:
            # 一轮可能包含几十条条件，限制连续请求的频率。
            pause = self._request_interval - (time.monotonic() - self._last_request_at)
            if pause > 0:
                time.sleep(pause)
            self._last_request_at = time.monotonic()
            with urlopen(request, timeout=15) as response:
                payload = json.loads(response.read().decode("utf-8"))
                self._update_cookie(response)
                return payload
        except HTTPError as exc:
            if exc.code == 429:
                retry_header = (exc.headers.get("Retry-After", "") if exc.headers else "").strip()
                retry_after = None
                if retry_header.isascii() and retry_header.isdigit():
                    retry_after = int(retry_header)
                elif retry_header:
                    try:
                        retry_after = max(0, parsedate_to_datetime(retry_header).timestamp() - time.time())
                    except (ValueError, TypeError, OverflowError, OSError):
                        pass
                wait = f"（建议等待 {retry_after:.0f} 秒）" if retry_after is not None else ""
                raise BuffRateLimitError(f"BUFF 请求过于频繁{wait}；请稍后再试。", retry_after=retry_after) from exc
            if exc.code in {401, 403}:
                raise BuffAuthenticationError("BUFF 登录已失效，请在“Cookie 与收货账号”中重新保存完整 Cookie。") from exc
            raise ValueError(f"BUFF 请求失败：HTTP {exc.code} {exc.reason}") from exc
        except (URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise ValueError(f"BUFF 请求失败：{exc}") from exc

    def _update_cookie(self, response: Any) -> None:
        """Merge Set-Cookie values and persist a rotated session/CSRF token."""

        headers = getattr(response, "headers", None)
        if headers is None:
            return
        get_all = getattr(headers, "get_all", None)
        values = get_all("Set-Cookie") if callable(get_all) else None
        if not values:
            return
        jar = SimpleCookie()
        jar.load(self._cookie_header)
        changed = False
        for header in values:
            update = SimpleCookie()
            update.load(header)
            for name, morsel in update.items():
                if jar.get(name) is None or jar[name].value != morsel.value:
                    changed = True
                jar[name] = morsel.value
        if changed:
            self._cookie_header = "; ".join(f"{name}={morsel.value}" for name, morsel in jar.items())
            if self._persist_cookies:
                self.store.set_cookie(self._cookie_header)

    def bound_steam_accounts(self) -> list[dict[str, str]]:
        url = "https://buff.163.com/account/api/steam/info"
        data = self._ok(self.request_json(url), "BUFF 绑定账号查询")
        items = data.get("items")
        if not isinstance(items, list):
            raise ValueError("BUFF 未返回绑定账号列表")
        accounts = {}
        for item in items:
            steam_id = str(item.get("steamid") or "")
            if len(steam_id) == 17 and steam_id.isascii() and steam_id.isdigit() and not item.get("is_expired"):
                accounts[steam_id] = {"steam_id": steam_id, "label": str(item.get("personaname") or steam_id)}
        return list(accounts.values())

    def listings(self, target: dict[str, Any]) -> list[Listing]:
        api = self.config["api"]
        template = str(api.get("listings_url_template") or "")
        if not template:
            raise ValueError("尚未配置 listings_url_template；请先从 BUFF 网络面板确认只读列表请求。")
        payload = self.request_json(template.format(goods_id=target["goods_id"]))
        if isinstance(payload, dict) and str(payload.get("code") or "").casefold() == "login required":
            raise BuffAuthenticationError("BUFF 登录已失效，请在“Cookie 与收货账号”中重新保存完整 Cookie。")
        if not isinstance(payload, dict) or payload.get("code") != "OK":
            raise ValueError(f"在售订单接口未返回成功：{payload.get('msg') if isinstance(payload, dict) else '响应格式无效'}")
        items = nested(payload, str(api.get("listings_items_path") or ""))
        if not isinstance(items, list):
            raise ValueError("列表响应未找到配置的 items 路径。")
        fields = api["fields"]
        result = []
        for item in items:
            try:
                result.append(Listing(
                    order_id=str(nested(item, fields["order_id"])),
                    price_cents=cents(nested(item, fields["price"])),
                    wear=float(nested(item, fields["wear"])),
                    buff_funds_supported=self.listing_supports_buff_funds(
                        nested(item, str(fields.get("payment_methods") or ""))
                        if fields.get("payment_methods") else None
                    ),
                ))
            except (TypeError, ValueError):
                continue
        return [listing for listing in result if listing.order_id and listing.order_id != "None"]

    @staticmethod
    def listing_supports_buff_funds(methods: Any) -> bool | None:
        """识别值得预检的挂单支付标记，以预检结果决定实际支付方式。"""

        if methods is None:
            return None
        method_ids = {str(code) for code in BUFF_AVAILABLE_FUNDS_METHODS}
        channel_names = {"buff可用资金", "alipay", "支付宝", "支持支付宝"}
        channel_markers = method_ids | channel_names
        if isinstance(methods, (int, float, str)):
            return str(methods).lower() in channel_markers
        if not isinstance(methods, list):
            return None
        for method in methods:
            if isinstance(method, dict) and (
                method.get("value") in BUFF_AVAILABLE_FUNDS_METHODS
                or str(method.get("value")) in method_ids
                or str(method.get("name", "")).lower() in channel_names
                or str(method.get("channel", "")).lower() == "alipay"
            ):
                return True
            if not isinstance(method, dict) and str(method).lower() in channel_markers:
                return True
        return False

    @staticmethod
    def _ok(payload: Any, action: str) -> dict[str, Any]:
        if isinstance(payload, dict) and str(payload.get("code") or "").casefold() == "login required":
            raise BuffAuthenticationError("BUFF 登录已失效，请在“Cookie 与收货账号”中重新保存完整 Cookie。")
        if isinstance(payload, dict) and str(payload.get("code") or "").casefold() == "sms logged in needs verification":
            raise BuffVerificationRequired(
                "请验证 BUFF 绑定的 Steam 账号。在「BUFF 配料」点击「打开 BUFF 验证」，"
                "任选一件商品，点击「购买」，在弹窗中登录绑定的 Steam 账号即可，无需下单或付款。"
                "完成后返回工作台，点击「使用 Edge 登录 BUFF」或重新导入 Cookie。"
            )
        if not isinstance(payload, dict) or payload.get("code") != "OK" or not isinstance(payload.get("data"), dict):
            message = (payload.get("error") or payload.get("msg")) if isinstance(payload, dict) else "响应格式无效"
            message = str(message).strip() if message is not None else "未提供错误说明"
            raise ValueError(f"{action}未返回成功：{message}（{response_shape(payload)}）")
        return payload["data"]

    def purchase_preview(self, target: dict[str, Any], listing: Listing) -> PurchasePlan:
        """自动扫描只选用 BUFF 可用资金。"""
        return self.purchase_options(target, listing, funds_only=True)[0]

    def purchase_options(self, target: dict[str, Any], listing: Listing, *,
                         funds_only: bool = False) -> tuple[PurchasePlan, ...]:
        """读取此挂单可提交的支付方式及含手续费金额。"""

        api = self.config["api"]
        query = urlencode({
            "game": "csgo",
            "sell_order_id": listing.order_id,
            "goods_id": str(target["goods_id"]),
            "price": f"{listing.price_cents / 100:.2f}",
            "allow_tradable_cooldown": 0,
            "cdkey_id": "",
            "steamid": str(target["receiver_steam_id"]),
        })
        referer = f"https://buff.163.com/goods/{target['goods_id']}"
        data = self._ok(self.request_json(f"{api['buy_preview_url']}?{query}", referer=referer), "购买预检")
        methods = data.get("pay_methods")
        if not isinstance(methods, list):
            raise ValueError("购买预检没有返回支付方式。")
        options: dict[int, PurchasePlan] = {}
        pending = list(reversed(methods))
        while pending:
            method = pending.pop()
            if not isinstance(method, dict):
                continue
            children = method.get("children")
            if isinstance(children, list):
                pending.extend(reversed(children))
            code, name, params = method.get("value"), method.get("name"), method.get("passback_params")
            if (type(code) is not int or code <= 0 or not isinstance(name, str) or not name.strip()
                    or not isinstance(params, str) or method.get("enough") is not True
                    or method.get("btn_clickable") is not True or method.get("free_password") is False
                    or method.get("ejzb_auth")):
                continue
            try:
                final_price = cents(method.get("price_with_pay_fee", data.get("discounted_price")))
            except (TypeError, ValueError, OverflowError):
                continue
            plan = PurchasePlan(final_price, code, params, str(data.get("used_cdkey_id") or ""), name.strip())
            if final_price >= 0 and (not funds_only or plan.uses_buff_funds):
                options.setdefault(code, plan)
        if not options:
            description = "可用的 BUFF 可用资金" if funds_only else "可直接下单的支付方式，请在 BUFF 收银台查看"
            raise BuffCandidateUnavailable(f"该挂单没有{description}")
        return tuple(sorted(options.values(), key=lambda plan: (not plan.uses_buff_funds, plan.final_price_cents)))

    def purchase(self, target: dict[str, Any], listing: Listing, plan: PurchasePlan) -> dict[str, Any]:
        api = self.config["api"]
        url = str(api.get("purchase_url") or "")
        if not url:
            raise ValueError("尚未配置 purchase_url；不会猜测或调用未核验的购买接口。")
        # 挂单价用于下单，预检返回的含手续费金额用于展示和限额。
        body = {
            "game": "csgo",
            "goods_id": int(target["goods_id"]),
            "sell_order_id": listing.order_id,
            "price": listing.price_cents / 100,
            "allow_tradable_cooldown": 0,
            "cdkey_id": plan.cdkey_id,
            "hide_non_epay": plan.uses_buff_funds,
            "passback_params": plan.passback_params,
            "pay_method": plan.pay_method,
            "steamid": str(target["receiver_steam_id"]),
            # 这是 BUFF 的业务字段，不是 CSRF Token；支付预检未给出值时必须保持为空。
            # CSRF Token 仅通过 X-CSRFToken 请求头发送。
            "token": "",
        }
        referer = f"https://buff.163.com/goods/{target['goods_id']}"
        return self._ok(self.request_json(url, body, referer=referer), "购买请求")

    def start_order_payment(self, bill_id: str, *, referer: str) -> dict[str, str]:
        """取得已提交订单的 BUFF 收银台响应。"""
        query = urlencode({"bill_order_id": bill_id})
        data = self._ok(self.request_json(f"{BILL_ORDER_PAY_URL}?{query}", referer=referer), "BUFF 收银台")
        if data.get("auto_pay") is True:
            return {}
        elements = data.get("elements")
        url = elements.get("url") if isinstance(elements, dict) else None
        if not isinstance(url, str) or not url or len(url) > 2048:
            raise ValueError("BUFF 收银台没有提供可打开的付款入口")
        if data.get("buff_pay_channel") == "wechatpay" and url.startswith(("weixin://wxpay/", "https://")):
            png = BytesIO()
            segno.make_qr(url).save(png, kind="png", scale=5)
            return {"qr": b64encode(png.getvalue()).decode("ascii")}
        parsed = urlsplit(url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username is not None or parsed.password is not None:
            raise ValueError("BUFF 收银台未返回 HTTPS 付款页面")
        return {"url": url}

    def request_seller_offer(
        self, target: dict[str, Any], order: dict[str, Any],
        stop_event: threading.Event, *, timeout: float = 60.0,
    ) -> str:
        """Confirm payment, then select the official seller-offer delivery flow once."""
        bill_id = str(order.get("id") or "")
        steam_id = str(target["receiver_steam_id"])
        if not bill_id:
            raise ValueError("下单响应缺少交易订单 ID，请在 BUFF 核对订单")
        if str(order.get("buyer_steamid")) != steam_id:
            raise ValueError("交易订单收货 SteamID 不一致")
        referer = "https://buff.163.com/market/buy_order/history?game=csgo"
        deadline = time.monotonic() + timeout
        while True:
            if stop_event.is_set():
                raise ValueError("本轮已停止，尚未确认卖家报价状态，请在 BUFF 处理已下单的订单")
            # Same GET and bill_orders encoding as BUFF's payment-status poller.
            data = self._ok(self.request_json(
                BILL_ORDER_INFO_URL + "?" + urlencode({"bill_orders": bill_id}), referer=referer), "交易订单查询")
            items = data.get("items")
            if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
                raise ValueError("交易订单查询没有返回唯一订单")
            live = items[0]
            if str(live.get("id")) != bill_id or str(live.get("buyer_steamid")) != steam_id:
                raise ValueError("查询到的交易订单 ID 或收货 SteamID 不一致")
            if live.get("game") != "csgo":
                raise ValueError("交易订单游戏不一致")
            state, mode, progress = live.get("state"), live.get("mode"), live.get("progress")
            if state in {"FAIL", "CANCELLED", "CANCELED", "CLOSED"} or progress in {104, 105, 106}:
                raise ValueError(f"交易订单支付或交付异常：{live.get('error_text') or state or progress}")
            if state == "SUCCESS":
                return "completed"
            if mode in {5, 8} and (live.get("is_seller_asked_to_send_offer") is True or progress == 309):
                return "already_requested"
            # Mode 2 is already the seller-delivery flow on the official website.
            if mode == 2 and state == "TO_DELIVER":
                return "seller_delivery"
            if mode in {5, 8} and (progress == 305 or mode == 5 and state == "TO_DELIVER"):
                if stop_event.is_set():
                    raise ValueError("本轮已停止，尚未请求卖家报价，请在 BUFF 处理已下单的订单")
                result = self._ok(self.request_json(ASK_SELLER_OFFER_URL, {
                    "bill_orders": [bill_id], "game": "csgo", "steamid": steam_id,
                }, referer=referer), "请求卖家发送报价")
                # HTTP/code OK alone is insufficient: BUFF reports a result per bill ID.
                if result.get(bill_id) != "OK":
                    raise ValueError(f"请求卖家发送报价未确认成功：{result.get(bill_id) or '缺少本订单结果'}")
                return "requested"
            if state != "PAYING" and progress not in {102, 103}:
                raise ValueError(f"当前订单状态不支持请求卖家报价（mode={mode}, state={state}, progress={progress}）")
            if time.monotonic() >= deadline:
                raise ValueError("等待支付确认超时，尚未请求卖家报价，请在 BUFF 核对订单")
            stop_event.wait(min(2.0, max(0, deadline - time.monotonic())))

    def inventory_count(self, steam_id: str) -> int:
        api = self.config["api"]
        template = str(api.get("inventory_url_template") or "")
        if not template:
            raise ValueError("尚未配置 inventory_url_template；请先核验 BUFF 库存的只读 JSON 请求。")
        payload = self.request_json(template.format(steam_id=steam_id))
        self._ok(payload, "库存查询")
        count = nested(payload, str(api.get("inventory_count_path") or ""))
        try:
            value = int(count)
        except (TypeError, ValueError) as exc:
            raise ValueError("库存响应未找到配置的总件数路径。") from exc
        if value < 0:
            raise ValueError("BUFF 返回的库存数量无效。")
        return value


class BuyerService:
    def __init__(self, store: Store) -> None:
        self.store = store
        self._lock = threading.Lock()
        self._run_stop = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def config(self) -> dict[str, Any]:
        saved = self.store.get_setting("config", {})
        saved_api = dict(saved.get("api", {}))
        saved_fields = saved_api.get("fields", {})
        if not isinstance(saved_fields, dict):
            saved_fields = {}
        # 旧版本会把空字符串保存到数据库；升级后用已经核验的在售订单接口替换它。
        if not str(saved_api.get("listings_url_template") or "").strip():
            saved_api.pop("listings_url_template", None)
        if not str(saved_api.get("inventory_url_template") or "").strip():
            saved_api.pop("inventory_url_template", None)
        # 旧配置保存的是空购买地址/通用模板；升级为已核验的 BUFF 接口。
        if not str(saved_api.get("buy_preview_url") or "").strip():
            saved_api.pop("buy_preview_url", None)
        if not str(saved_api.get("purchase_url") or "").strip():
            saved_api.pop("purchase_url", None)
        # API 的 fields 是嵌套配置。保留老配置的订单/价格/磨损字段，同时补上新版本的支付方式字段。
        merged = {
            **DEFAULT_CONFIG,
            **saved,
            "api": {
                **DEFAULT_CONFIG["api"],
                **saved_api,
                "fields": {**DEFAULT_CONFIG["api"]["fields"], **saved_fields},
            },
        }
        normalized_targets = []
        for index, target in enumerate(merged["targets"]):
            # 已保存的旧目标没有 ID；稳定生成一个，仅用于本轮勾选，不改变匹配条件。
            target = dict(target)
            target.setdefault("id", f"legacy-{index}-{target.get('goods_id', '')}-{target.get('receiver_steam_id', '')}")
            normalized_targets.append(target)
        merged["targets"] = normalized_targets
        merged["groups"] = [dict(group) for group in merged.get("groups", []) if isinstance(group, dict)]
        return merged

    def set_config(self, value: dict[str, Any]) -> None:
        value_api = value.get("api", {})
        if not isinstance(value_api, dict):
            raise ValueError("api 配置必须为对象。")
        value_fields = value_api.get("fields", {})
        if not isinstance(value_fields, dict):
            raise ValueError("api.fields 配置必须为对象。")
        candidate = {
            **DEFAULT_CONFIG,
            **value,
            "api": {
                **DEFAULT_CONFIG["api"],
                **value_api,
                "fields": {**DEFAULT_CONFIG["api"]["fields"], **value_fields},
            },
        }
        if int(candidate["poll_interval_seconds"]) < 60:
            raise ValueError("poll_interval_seconds 不得低于 60。")
        if not 1 <= int(candidate["max_purchases_per_run"]) <= 30:
            raise ValueError("单轮购买上限必须在 1 到 30 件之间。")
        if float(candidate["daily_spend_limit_cny"]) <= 0 or int(candidate["inventory_limit"]) < 1:
            raise ValueError("预算和库存上限必须为正数。")
        for target in candidate["targets"]:
            required = ("goods_id", "receiver_steam_id", "max_price", "min_wear", "max_wear")
            if any(key not in target for key in required):
                raise ValueError("每个目标必须包含 goods_id、receiver_steam_id、max_price、min_wear、max_wear。")
            if float(target["max_price"]) <= 0 or not 0 <= float(target["min_wear"]) <= float(target["max_wear"]) <= 1:
                raise ValueError(f"目标 {target.get('goods_id')} 的价格或磨损范围无效。")
        target_ids = [str(target.get("id") or "") for target in candidate["targets"]]
        if any(not target_id for target_id in target_ids) or len(target_ids) != len(set(target_ids)):
            raise ValueError("每个目标必须有唯一 ID。")
        groups = candidate.get("groups", [])
        if not isinstance(groups, list):
            raise ValueError("监控分组必须是列表。")
        group_ids, grouped_target_ids = [], set()
        for group in groups:
            if not isinstance(group, dict):
                raise ValueError("监控分组格式无效。")
            group_id, name, members = str(group.get("id") or ""), str(group.get("name") or "").strip(), group.get("target_ids", [])
            if not group_id or not name or not isinstance(members, list) or not all(isinstance(member, str) for member in members):
                raise ValueError("每个监控分组必须包含名称、唯一 ID 和目标列表。")
            if group_id in group_ids:
                raise ValueError("每个监控分组必须有唯一 ID。")
            group_ids.append(group_id)
            for member in members:
                if member not in target_ids:
                    raise ValueError("监控分组包含不存在的条件。")
                if member in grouped_target_ids:
                    raise ValueError("一个监控条件只能加入一个分组。")
                grouped_target_ids.add(member)
        self.store.set_setting("config", candidate)

    def status(self) -> dict[str, Any]:
        config = self.config()
        return {
            "enabled": config["enabled"], "dry_run": config["dry_run"], "cookie_saved": self.store.has_cookie(),
            "run_mode": "manual",
            "scan_running": self._lock.locked(), "stop_requested": self._run_stop.is_set(),
            "max_purchases_per_run": config["max_purchases_per_run"],
            "daily_reserved_cny": self.store.reserved_cents() / 100, "events": self.store.events(30),
        }

    def accounts(self) -> list[dict[str, Any]]:
        accounts = self.store.get_setting("accounts", [])
        result = []
        for account in accounts:
            snapshot = self.store.inventory(str(account["steam_id"]))
            result.append({**account, "inventory": snapshot})
        return result

    def add_account(self, label: str, steam_id: str) -> list[dict[str, Any]]:
        label, steam_id = label.strip(), steam_id.strip()
        if not label or not steam_id.isdigit() or len(steam_id) < 15:
            raise ValueError("账号名称或 Steam ID 无效。")
        accounts = self.store.get_setting("accounts", [])
        if any(str(account["steam_id"]) == steam_id for account in accounts):
            raise ValueError("该 Steam ID 已存在。")
        accounts.append({"label": label, "steam_id": steam_id})
        self.store.set_setting("accounts", accounts)
        return self.accounts()

    def sync_inventory(self, steam_id: str) -> dict[str, int]:
        steam_id = steam_id.strip()
        if not any(str(account["steam_id"]) == steam_id for account in self.store.get_setting("accounts", [])):
            raise ValueError("找不到该 Steam 账号。")
        if not self.store.has_cookie():
            raise ValueError("请先保存 BUFF Cookie。")
        count = BuffGateway(self.store, self.config()).inventory_count(steam_id)
        self.store.snapshot_inventory(steam_id, count)
        self.store.event("info", f"已同步 {steam_id} 的 BUFF 库存：{count} 件。")
        return {"steam_id": steam_id, "item_count": count}

    def sync_all_inventory(self) -> list[dict[str, Any]]:
        accounts = self.store.get_setting("accounts", [])
        if not accounts:
            raise ValueError("请先添加收货账号。")
        if not self.store.has_cookie():
            raise ValueError("请先保存 BUFF Cookie。")
        gateway = BuffGateway(self.store, self.config())
        results = []
        for account in accounts:
            steam_id = str(account["steam_id"])
            count = gateway.inventory_count(steam_id)
            self.store.snapshot_inventory(steam_id, count)
            results.append({"label": account["label"], "steam_id": steam_id, "item_count": count})
        self.store.event("info", f"已刷新 {len(results)} 个收货账号的 BUFF 库存数量。")
        return results

    def import_browser_cookie(self, cookie: str) -> str:
        """Validate a captured browser session before replacing the saved secret."""

        if not cookie_value(cookie, "session") or not cookie_value(cookie, "csrf_token"):
            raise BuffAuthenticationError("登录窗口尚未取得完整 BUFF 会话，请登录后重试。")
        accounts = self.store.get_setting("accounts", [])
        if accounts:
            class TemporaryCookieStore:
                def __init__(self, value: str) -> None:
                    self.value = value

                def cookie(self) -> str:
                    return self.value

                def set_cookie(self, value: str) -> None:
                    self.value = value

            temporary = TemporaryCookieStore(cookie)
            count = BuffGateway(temporary, self.config()).inventory_count(str(accounts[0]["steam_id"]))
            cookie = temporary.value
            validation = f"已用 {accounts[0]['label']} 的库存接口验证登录状态（{count} 件）。"
        else:
            validation = "尚未添加收货账号，Cookie 已保存但登录状态未验证。"
        self.store.set_cookie(cookie)
        self.store.event("info", "已从专用浏览器导入并加密保存 BUFF Cookie。")
        return validation

    def targets(self) -> list[dict[str, Any]]:
        return list(self.config()["targets"])

    def groups(self) -> list[dict[str, Any]]:
        return list(self.config()["groups"])

    def run_selection(self) -> dict[str, list[str]]:
        saved = self.store.get_setting("run_selection", {})
        if not isinstance(saved, dict):
            saved = {}
        target_ids = {target["id"] for target in self.targets()}
        group_ids = {group["id"] for group in self.groups()}
        return {
            "group_ids": [value for value in dict.fromkeys(saved.get("group_ids", [])) if value in group_ids],
            "target_ids": [value for value in dict.fromkeys(saved.get("target_ids", [])) if value in target_ids],
        }

    def set_run_selection(self, group_ids: list[str], target_ids: list[str]) -> dict[str, list[str]]:
        known_groups = {group["id"] for group in self.groups()}
        known_targets = {target["id"] for target in self.targets()}
        if any(value not in known_groups for value in group_ids) or any(value not in known_targets for value in target_ids):
            raise ValueError("本轮监控清单包含已删除的分组或条件，请刷新后重试。")
        selected = {"group_ids": list(dict.fromkeys(group_ids)), "target_ids": list(dict.fromkeys(target_ids))}
        self.store.set_setting("run_selection", selected)
        return selected

    def selected_run_target_ids(self) -> list[str]:
        selected = self.run_selection()
        group_members = [target_id for group in self.groups() if group["id"] in selected["group_ids"]
                         for target_id in group["target_ids"]]
        return list(dict.fromkeys([*group_members, *selected["target_ids"]]))

    def add_target(self, value: dict[str, Any]) -> list[dict[str, Any]]:
        account_ids = {str(account["steam_id"]) for account in self.store.get_setting("accounts", [])}
        target = {
            "id": uuid.uuid4().hex,
            "name": str(value.get("name") or "").strip(),
            "goods_id": str(value.get("goods_id") or "").strip(),
            "receiver_steam_id": str(value.get("receiver_steam_id") or "").strip(),
            "max_price": value.get("max_price"),
            "min_wear": value.get("min_wear"),
            "max_wear": value.get("max_wear"),
            "enabled": True,
        }
        if target["receiver_steam_id"] not in account_ids:
            raise ValueError("请选择已录入的收货 Steam 账号。")
        config = self.config()
        group_id = str(value.get("group_id") or "").strip()
        groups = [dict(group) for group in config["groups"]]
        if group_id:
            group = next((item for item in groups if item["id"] == group_id), None)
            if group is None:
                raise ValueError("找不到所选监控分组。")
            group["target_ids"] = [*group["target_ids"], target["id"]]
        self.set_config({**config, "targets": [*config["targets"], target], "groups": groups})
        return self.targets()

    def delete_target(self, target_id: str) -> list[dict[str, Any]]:
        """删除一个监控条件；未知 ID 视为无效请求，避免误以为删除成功。"""

        target_id = target_id.strip()
        config = self.config()
        targets = [target for target in config["targets"] if target["id"] != target_id]
        if len(targets) == len(config["targets"]):
            raise ValueError("找不到该监控条件。")
        groups = [
            {**group, "target_ids": [member for member in group["target_ids"] if member != target_id]}
            for group in config["groups"]
        ]
        self.set_config({**config, "targets": targets, "groups": groups})
        self.store.set_setting("run_selection", self.run_selection())
        self.store.event("info", f"已删除监控条件：{target_id}。")
        return self.targets()

    def update_target(self, target_id: str, value: dict[str, Any]) -> list[dict[str, Any]]:
        config = self.config()
        previous = next((target for target in config["targets"] if target["id"] == target_id), None)
        if previous is None:
            raise ValueError("找不到该监控条件。")
        receiver_id = str(value.get("receiver_steam_id") or "").strip()
        if receiver_id not in {str(account["steam_id"]) for account in self.store.get_setting("accounts", [])}:
            raise ValueError("请选择已录入的收货 Steam 账号。")
        updated = {**previous, **{key: value[key] for key in
                   ("name", "goods_id", "receiver_steam_id", "max_price", "min_wear", "max_wear") if key in value}}
        updated["name"] = str(updated.get("name") or "").strip()
        updated["goods_id"] = str(updated.get("goods_id") or "").strip()
        updated["receiver_steam_id"] = receiver_id
        if not updated["goods_id"]:
            raise ValueError("请填写 BUFF 商品 ID。")
        group_id = str(value.get("group_id") or "")
        groups = [{**group, "target_ids": [member for member in group["target_ids"] if member != target_id]}
                  for group in config["groups"]]
        if group_id:
            group = next((group for group in groups if group["id"] == group_id), None)
            if group is None:
                raise ValueError("找不到所选监控分组。")
            group["target_ids"].append(target_id)
        targets = [updated if target["id"] == target_id else target for target in config["targets"]]
        self.set_config({**config, "targets": targets, "groups": groups})
        self.store.event("info", f"已修改监控条件：{target_id}。")
        return self.targets()

    def add_group(self, name: str) -> list[dict[str, Any]]:
        name = name.strip()
        if not name:
            raise ValueError("请填写分组名称。")
        if len(name) > 80:
            raise ValueError("分组名称不能超过 80 个字符。")
        config = self.config()
        if any(group["name"] == name for group in config["groups"]):
            raise ValueError("已存在同名监控分组。")
        group = {"id": uuid.uuid4().hex, "name": name, "target_ids": []}
        self.set_config({**config, "groups": [*config["groups"], group]})
        self.store.event("info", f"已创建监控分组：{name}。")
        return self.groups()

    def delete_group(self, group_id: str) -> list[dict[str, Any]]:
        group_id = group_id.strip()
        config = self.config()
        groups = [group for group in config["groups"] if group["id"] != group_id]
        if len(groups) == len(config["groups"]):
            raise ValueError("找不到该监控分组。")
        self.set_config({**config, "groups": groups})
        self.store.set_setting("run_selection", self.run_selection())
        self.store.event("info", f"已解散监控分组：{group_id}。")
        return self.groups()

    def update_group(self, group_id: str, name: str) -> list[dict[str, Any]]:
        name = name.strip()
        if not name or len(name) > 80:
            raise ValueError("分组名称不能为空且不能超过 80 个字符。")
        config = self.config()
        if not any(group["id"] == group_id for group in config["groups"]):
            raise ValueError("找不到该监控分组。")
        if any(group["name"] == name and group["id"] != group_id for group in config["groups"]):
            raise ValueError("已存在同名监控分组。")
        groups = [{**group, "name": name} if group["id"] == group_id else group for group in config["groups"]]
        self.set_config({**config, "groups": groups})
        self.store.event("info", f"已修改监控分组：{name}。")
        return self.groups()

    def assign_target_group(self, target_id: str, group_id: str | None) -> list[dict[str, Any]]:
        target_id = target_id.strip()
        config = self.config()
        if not any(target["id"] == target_id for target in config["targets"]):
            raise ValueError("找不到该监控条件。")
        group_id = str(group_id or "").strip()
        groups = [
            {**group, "target_ids": [member for member in group["target_ids"] if member != target_id]}
            for group in config["groups"]
        ]
        if group_id:
            group = next((item for item in groups if item["id"] == group_id), None)
            if group is None:
                raise ValueError("找不到所选监控分组。")
            group["target_ids"].append(target_id)
        self.set_config({**config, "groups": groups})
        return self.groups()

    def preflight(
        self,
        config: dict[str, Any],
        target: dict[str, Any],
        amount_cents: int,
        pending_inventory: int = 0,
        dry_run_reserved_cents: int = 0,
    ) -> str | None:
        inventory = self.store.inventory(str(target["receiver_steam_id"]))
        if inventory is None:
            return "收货 Steam 账号没有库存快照。"
        if time.time() - inventory["recorded_at"] > int(config["inventory_snapshot_max_age_minutes"]) * 60:
            return "库存快照已过期。"
        current_count = inventory["item_count"] + pending_inventory
        if current_count >= int(config["inventory_limit"]):
            return f"库存 {current_count} 件，已达到上限。"
        if amount_cents + self.store.reserved_cents() + dry_run_reserved_cents > cents(config["daily_spend_limit_cny"]):
            return "会超过每日预算。"
        return None

    def stop_run(self) -> bool:
        """请求停止正在执行的一轮扫描；不能撤销已发出的 BUFF 请求。"""

        if not self._lock.locked():
            return False
        self._run_stop.set()
        return True

    def run_once(self, selected_target_ids: list[str] | None = None, purchase_limit: int | None = None) -> list[str]:
        if not self._lock.acquire(blocking=False):
            return ["错误：上一轮购买扫描仍在运行。"]
        self._run_stop.clear()
        try:
            config = self.config()
            if not config["enabled"]:
                return ["错误：服务未启用。"]
            if not self.store.has_cookie():
                return ["错误：未保存 Cookie，请先在“Cookie 与收货账号”中保存。"]
            configured_limit = int(config["max_purchases_per_run"])
            limit = configured_limit if purchase_limit is None else int(purchase_limit)
            if not 1 <= limit <= 30:
                return ["错误：本轮购买上限必须在 1 到 30 件之间。"]
            selected = set(selected_target_ids or [])
            targets = [target for target in config["targets"] if target.get("enabled", True)
                       and (not selected_target_ids or target["id"] in selected)]
            if selected_target_ids is not None and not targets:
                return ["错误：请至少勾选一个有效的监控条件。"]
            gateway, events, completed = BuffGateway(self.store, config), [], 0
            planned_inventory: dict[str, int] = {}
            dry_run_reserved_cents = 0

            def stopped() -> list[str] | None:
                if not self._run_stop.is_set():
                    return None
                message = "已按要求停止本轮扫描；未提交的候选订单不会继续购买。"
                self.store.event("info", message)
                events.append(message)
                return events

            # 本轮手动扫描开始时，自动刷新涉及收货账号的库存；避免人工快照过期造成误买。
            refreshed_accounts: set[str] = set()
            for target in targets:
                if result := stopped():
                    return result
                steam_id = str(target["receiver_steam_id"])
                if steam_id in refreshed_accounts:
                    continue
                try:
                    count = gateway.inventory_count(steam_id)
                    self.store.snapshot_inventory(steam_id, count)
                    refreshed_accounts.add(steam_id)
                except ValueError as exc:
                    message = f"错误：账号 {steam_id} 库存同步失败：{exc}"
                    self.store.event("error", message); events.append(message)
                    return events
                if result := stopped():
                    return result
            stop_scan = False
            for target in targets:
                if result := stopped():
                    return result
                if completed >= limit:
                    message = f"已达到本轮 {limit} 件上限，剩余候选订单未执行。"
                    self.store.event("info", message); events.append(message); break
                try:
                    listings = gateway.listings(target)
                    candidates = [listing for listing in listings if listing.price_cents <= cents(target["max_price"])
                                  and float(target["min_wear"]) <= listing.wear <= float(target["max_wear"])
                                  and not self.store.order_handled(listing.order_id)]
                    matched = sorted((listing for listing in candidates if listing.buff_funds_supported is not False),
                                     key=lambda listing: (listing.price_cents, listing.wear))
                    if not matched:
                        continue
                    for candidate in matched:
                        if result := stopped():
                            return result
                        if completed >= limit:
                            message = f"已达到本轮 {limit} 件上限，剩余候选订单未执行。"
                            self.store.event("info", message); events.append(message)
                            stop_scan = True
                            break
                        try:
                            candidate_plan = gateway.purchase_preview(target, candidate)
                        except BuffCandidateUnavailable:
                            continue
                        except (BuffAuthenticationError, BuffRateLimitError, BuffVerificationRequired) as exc:
                            message = f"错误：{exc}"
                            self.store.event("error", message); events.append(message)
                            return events
                        except ValueError as exc:
                            message = f"错误：订单 {candidate.order_id} 预检失败：{exc}"
                            self.store.event("error", message); events.append(message)
                            return events
                        if result := stopped():
                            return result
                        if candidate_plan.final_price_cents > cents(target["max_price"]):
                            continue
                        steam_id = str(target["receiver_steam_id"])
                        blocked = self.preflight(
                            config, target, candidate_plan.final_price_cents,
                            planned_inventory.get(steam_id, 0), dry_run_reserved_cents,
                        )
                        if blocked:
                            message = f"订单未购买：{candidate.order_id}，{blocked}"
                            self.store.event("warn", message); events.append(message)
                            # 同一账号的库存/预算不会在本轮后续候选中变得更宽松。
                            break
                        summary = (f"命中 {target.get('name') or target['goods_id']} / {candidate.order_id} / "
                                   f"¥{candidate_plan.final_price_cents / 100:.2f} / 磨损 {candidate.wear} / BUFF可用资金")
                        if config["dry_run"]:
                            self.store.record_order(candidate.order_id, "dry_run")
                            self.store.event("info", "干跑：" + summary); events.append("干跑：" + summary)
                            completed += 1
                            planned_inventory[steam_id] = planned_inventory.get(steam_id, 0) + 1
                            dry_run_reserved_cents += candidate_plan.final_price_cents
                            continue
                        if result := stopped():
                            return result
                        if not self.store.reserve(candidate_plan.final_price_cents, cents(config["daily_spend_limit_cny"])):
                            message = f"订单未购买：{candidate.order_id}，预算预留失败。"
                            self.store.event("warn", message); events.append(message)
                            break
                        if self._run_stop.is_set():
                            self.store.release(candidate_plan.final_price_cents)
                            return stopped() or events
                        # 请求超时等情况无法判断订单是否已创建，预留预算、停止本轮，交由人工核对。
                        planned_inventory[steam_id] = planned_inventory.get(steam_id, 0) + 1
                        self.store.record_order(candidate.order_id, "submitted")
                        try:
                            order = gateway.purchase(target, candidate, candidate_plan)
                        except ValueError as exc:
                            if any(code in str(exc) for code in ("CSRF Verification Error", "Invalid Argument")):
                                # 这是服务端明确拒绝，订单不可能已创建；释放本次预留，保留为可重试状态。
                                self.store.release(candidate_plan.final_price_cents)
                                self.store.record_order(candidate.order_id, "rejected")
                                message = (f"错误：购买 {candidate.order_id} 被 BUFF 明确拒绝（{response_shape({'code': str(exc).split("code=")[-1].split("，")[0]})}），"
                                           f"已释放本次 ¥{candidate_plan.final_price_cents / 100:.2f} 预留并停止本轮。")
                                self.store.event("error", message); events.append(message)
                                return events
                            message = f"错误：购买 {candidate.order_id} 的结果不确定，已停止本轮，请先核对 BUFF 订单：{exc}"
                            self.store.event("error", message); events.append(message)
                            return events
                        if str(order.get("buyer_steamid")) != steam_id:
                            message = f"错误：购买 {candidate.order_id} 的收货 Steam 账号不一致，已停止本轮并保留订单：{summary}"
                            self.store.event("error", message); events.append(message)
                            return events
                        purchase_summary = f"{summary} / 交易订单 {order.get('id') or '未返回'} / 收货 {steam_id}"
                        self.store.event("info", "已提交购买：" + purchase_summary); events.append("已提交购买：" + purchase_summary)
                        completed += 1
                        self.store.record_order(candidate.order_id, "seller_offer_pending")
                        try:
                            delivery = gateway.request_seller_offer(target, order, self._run_stop)
                        except ValueError as exc:
                            self.store.record_order(candidate.order_id, "seller_offer_unconfirmed")
                            message = (f"错误：交易订单 {order.get('id') or '未返回'} 已提交购买，但卖家报价处理未完成：{exc}。"
                                       "已停止本轮并保留订单和预算，请在 BUFF 核对；不会重新购买或重复请求报价。")
                            self.store.event("error", message); events.append(message)
                            return events
                        self.store.record_order(candidate.order_id, "seller_offer_" + delivery)
                        if delivery == "completed":
                            message = "订单已完成：" + purchase_summary
                        elif delivery == "seller_delivery":
                            message = "已等待卖家发货：" + purchase_summary
                        else:
                            message = "已请求卖家报价：" + purchase_summary
                            if delivery == "already_requested":
                                message += " / 订单已处于卖家报价流程"
                        self.store.event("info", message); events.append(message)
                except ValueError as exc:
                    message = f"错误：目标 {target.get('goods_id')}：{exc}"
                    self.store.event("error", message); events.append(message)
                    return events
                if stop_scan:
                    break
            return events or ["本轮没有符合条件的新订单。"]
        finally:
            self._run_stop.clear()
            self._lock.release()

    def start(self) -> None:
        if self._thread and self._thread.is_alive(): return
        self._stop.clear()
        self._thread = threading.Thread(target=self._worker, daemon=True, name="buff-low-frequency-worker")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _worker(self) -> None:
        # 保留该方法只是兼容旧进程；server 不再启动自动轮询线程。
        while not self._stop.is_set():
            self.run_once()
            self._stop.wait(max(60, int(self.config()["poll_interval_seconds"])))
