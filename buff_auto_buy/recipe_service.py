"""One search, one review, and explicit purchase of the reviewed BUFF orders."""

from __future__ import annotations

import math
import re
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, replace
from threading import Event, Lock
from typing import Any, TypeVar
from uuid import uuid4
from urllib.parse import urlencode

from src.float_calculator import SearchCancelled
from src.live_special import validate_live_target
from src.skin_range_db import SkinRangeDatabase, SkinRecord, normalize_skin_name
from src.tradeup import ResolvedInput, STATTRAK_PATTERN, SOUVENIR_PATTERN, calculate_contract

from .recipe_market import BUYER_MODES, BUY_HISTORY, Goods, Material, Solution, discover_goods, read_listings
from .recipe_search import listing_pages, next_round, normalized_wear, refine_solution, solution_is_current
from .service import (
    BILL_ORDER_INFO_URL, DEFAULT_CONFIG, BuffAuthenticationError, BuffCandidateUnavailable, BuffGateway,
    BuffRateLimitError, BuyerService, Listing, PurchasePlan, cookie_value,
)
from .store import RECIPE_JOURNAL

REQUEST_LIMIT = 24
REQUEST_INTERVAL = 1.75
SEARCH_REQUEST_INTERVAL = 3.8
RATE_LIMIT_COOLDOWN = 65
RATE_LIMIT_RETRIES = 2
PREVIEW_LIFETIME = 120
SESSION_CHECK_SECONDS = 60
RECEIVER_SETTING = "buff_recipe_receiver"
T = TypeVar("T")


def search_recipe_targets(database: SkinRangeDatabase, query: str) -> list[str]:
    """Match words in a local skin name and keep only ten-item contract outputs."""
    normalized = normalize_skin_name(query).casefold()
    words = normalized.replace("|", " ").split()
    if not words:
        return []
    eligible = {target for skin in database.skins if skin.can_trade_up for target in skin.outcome_ids}
    prefix = "StatTrak™ " if STATTRAK_PATTERN.match(query) else ""
    matches = [skin.name for skin in database.search_skins(words[0], limit=None)
               if skin.id in eligible and all(word in skin.name.casefold() for word in words)]
    names = sorted(dict.fromkeys(matches), key=lambda name: name.casefold() != normalized)
    return [prefix + name for name in names[:16]]


@dataclass(frozen=True)
class Recipe:
    id: str
    target: SkinRecord
    target_wear: str
    precision: str
    solution: Solution
    fixed_count: int
    receiver: str


@dataclass(frozen=True)
class Review:
    token: str
    recipe: Recipe
    receiver: str
    gateway: BuffGateway
    payments: tuple[tuple[PurchasePlan, ...], ...]
    expires_at: float

    @property
    def total(self) -> int:
        return sum(options[0].final_price_cents for options in self.payments)


class RecipeService:
    def __init__(self, buyer: BuyerService) -> None:
        self.buyer = buyer
        self._lock = Lock()
        self._stop = Event()
        self._phase = ""
        self._goods: dict[tuple[str, bool], list[Goods]] = {}
        self._recipe: Recipe | None = None
        self._review: Review | None = None
        self._excluded: set[str] = set()
        self._session = "saved" if buyer.store.has_cookie() else "missing"
        self._accounts: list[dict[str, str]] = []
        self._checked_at = 0.0
        self._search_progress = ""

    @property
    def busy(self) -> bool:
        return self._lock.locked()

    def stop(self) -> bool:
        if self._phase in {"search", "purchase"}:
            self._stop.set()
            return True
        return False

    def _start(self, phase: str) -> None:
        if not self._lock.acquire(blocking=False):
            raise ValueError("BUFF 配料正在处理上一个请求")
        self._stop.clear()
        self._phase = phase

    def _finish(self) -> None:
        self._phase = ""
        self._lock.release()

    def _check_stop(self) -> None:
        if self._stop.is_set():
            raise SearchCancelled("配料搜索已停止")

    def _gateway(self, config: dict, *, cookie: str | None = None,
                 request_interval: float = REQUEST_INTERVAL) -> BuffGateway:
        return BuffGateway(self.buyer.store, {**config, "api": DEFAULT_CONFIG["api"]},
                           request_interval=request_interval, cookie_header=cookie)

    def status(self) -> dict:
        selected = self.buyer.store.get_setting(RECEIVER_SETTING, "")
        if selected not in {row["steam_id"] for row in self._accounts}:
            selected = self._accounts[0]["steam_id"] if len(self._accounts) == 1 else ""
        return {"session": self._session, "accounts": self._accounts, "receiver": selected,
                "last": self.last_purchase(), "search_progress": self._search_progress if self._phase == "search" else ""}

    def _expire_session(self) -> None:
        self._session, self._accounts, self._checked_at = "expired", [], time.monotonic()

    def _load_accounts(self, gateway: BuffGateway) -> None:
        try:
            accounts = gateway.bound_steam_accounts()
        except BuffAuthenticationError:
            self._expire_session()
            raise
        self._accounts, self._session, self._checked_at = accounts, "active", time.monotonic()

    def refresh_receivers(self, *, force: bool = False) -> dict:
        if self.busy or (not force and self._checked_at and time.monotonic() - self._checked_at < SESSION_CHECK_SECONDS):
            return self.status()
        self._start("session")
        try:
            if self.buyer.store.has_cookie():
                try:
                    self._load_accounts(self._gateway(self.buyer.config()))
                except BuffAuthenticationError:
                    pass
            else:
                self._session, self._accounts = "missing", []
            return self.status()
        finally:
            self._finish()

    def save_cookie(self, cookie: str) -> dict:
        self._start("session")
        try:
            if not cookie_value(cookie, "session") or not cookie_value(cookie, "csrf_token"):
                raise BuffAuthenticationError("BUFF 会话不完整，请重新登录")
            gateway = self._gateway(self.buyer.config(), cookie=cookie)
            accounts = gateway.bound_steam_accounts()
            self.buyer.store.set_cookie(gateway._cookie_header)
            self._accounts, self._session, self._checked_at = accounts, "active", time.monotonic()
            return self.status()
        finally:
            self._finish()

    def delete_cookie(self) -> None:
        self._start("session")
        try:
            self.buyer.store.delete_cookie()
            self._session, self._accounts, self._checked_at = "missing", [], 0.0
        finally:
            self._finish()

    def select_receiver(self, receiver: str) -> None:
        if self._session != "active" or receiver not in {row["steam_id"] for row in self._accounts}:
            raise ValueError("请选择当前 BUFF 会话绑定的 Steam 账号")
        self.buyer.store.set_setting(RECEIVER_SETTING, receiver)

    def last_purchase(self) -> dict | None:
        return self.buyer.store.get_setting(RECIPE_JOURNAL, None)

    def _read_paid(self, database: SkinRangeDatabase, journal: dict) -> tuple[Material, ...]:
        rows = journal.get("orders", [])
        if journal.get("uncertain"):
            raise ValueError("上一组有结果待核对的订单。请先在 BUFF 购买记录核对，避免重复购买。")
        if not rows or len(rows) >= 10:
            raise ValueError("没有可补齐的部分购买记录")
        result = []
        for row in rows:
            skin = database.require_skin(row["skin_id"])
            goods = Goods(row["goods_id"], row["name"], skin, row["variant"], skin.minimum, skin.maximum, 0)
            result.append(Material(goods, Listing(row["order_id"], row["price_cents"], float(row["wear"])),
                                   row["asset_id"], row["wear"], row.get("paint_seed")))
        return tuple(result)

    def search(self, database: SkinRangeDatabase, name: str, wear: str, precision: str, *, repair: bool = False,
               progress: Callable[[str], None] = lambda _message: None) -> dict:
        self._start("search")
        self._search_progress = ""
        try:
            self._recipe = self._review = None
            fixed: tuple[Material, ...] = ()
            receiver = ""
            if repair:
                journal = self.last_purchase() or {}
                fixed = self._read_paid(database, journal)
                name, wear, precision, receiver = (journal[key] for key in ("name", "target_wear", "precision", "receiver"))
            if SOUVENIR_PATTERN.match(name) or "（纪念品）" in name:
                raise ValueError("纪念品材料汰换后产出普通饰品，请输入普通版本的目标名称")
            stattrak = bool(STATTRAK_PATTERN.match(name))
            target, lower, upper, _, ranges = validate_live_target(
                database, target_skin_value=name, target_float_value=wear, precision_value=precision)
            skins = [skin for skin in database.skins if target.id in skin.outcome_ids
                     and skin.can_trade_up and skin.rarity_rank == target.rarity_rank - 1]
            if not skins:
                raise ValueError("皮肤目录内找不到该目标的上一品质材料")
            gateway = self._gateway(self.buyer.config(), request_interval=SEARCH_REQUEST_INTERVAL)
            requests = retries = last_solve = 0
            coverage: set[str] = set()
            first_sides: dict[str, int] = {}
            candidates: dict[str, Material] = {}
            solution = Solution((), None, False)
            notice = ""
            cancelled = False
            normalized = (float(wear) - target.minimum) / (target.maximum - target.minimum)
            used = sum(map(normalized_wear, fixed))
            center = min(1.0, max(0.0, (10 * normalized - used) / (10 - len(fixed))))

            def report(message: str) -> None:
                self._search_progress = message
                progress(message)

            def solve() -> None:
                nonlocal solution, last_solve
                report(f"计算 {len(candidates)} 件挂单的最低价组合…")
                solution = refine_solution(candidates, solution, lower, upper, ranges, fixed, self._stop.is_set)
                last_solve = requests
                if solution.materials:
                    cost = sum(row.listing.price_cents for row in solution.materials[len(fixed):])
                    report(f"已查 {requests} 页 · 目前最低 ¥{cost / 100:.2f}")

            def retry(read: Callable[[], T]) -> T:
                nonlocal retries
                while True:
                    self._check_stop()
                    try:
                        return read()
                    except BuffRateLimitError as error:
                        if retries >= RATE_LIMIT_RETRIES:
                            raise
                        retries += 1
                        duration = error.retry_after if error.retry_after is not None else RATE_LIMIT_COOLDOWN
                        deadline = time.monotonic() + max(SEARCH_REQUEST_INTERVAL, duration)
                        if requests > last_solve and len(candidates) >= 10 - len(fixed):
                            solve()
                        remaining = deadline - time.monotonic()
                        while remaining > 0:
                            report(f"BUFF 限流 · {math.ceil(remaining)} 秒后续查 · 已保留 {requests} 页、{len(candidates)} 件候选")
                            if self._stop.wait(min(remaining, 5)):
                                self._check_stop()
                            remaining = deadline - time.monotonic()

            def read_catalog(url: str) -> Any:
                return retry(lambda: gateway.request_json(url))

            try:
                goods: list[Goods] = []
                for index, skin in enumerate(skins, 1):
                    self._check_stop()
                    report(f"匹配 BUFF 商品 · {index}/{len(skins)} · {skin.name}")
                    key = (skin.id, stattrak)
                    if key not in self._goods:
                        matches = discover_goods(gateway, skin, stattrak, request=read_catalog)
                        if matches:
                            self._goods[key] = matches
                    goods.extend(self._goods.get(key, ()))
                pages = listing_pages(goods, center)
                if not pages:
                    raise ValueError("BUFF 商品搜索未匹配到可用材料，请检查目标版本或稍后再试")
                limit = max(REQUEST_LIMIT, len(pages))
                round_number = 0
                while requests < limit:
                    plan = next_round(pages, round_number, center, candidates.values(), first_sides)
                    if not plan:
                        break
                    for page in plan[:limit - requests]:
                        report(f"第 {round_number + 1} 轮 · {requests + 1}/{limit} 页 · "
                               f"已查 {len(coverage)}/{len(skins)} 种 · {page.goods.skin.name}")
                        rows, more = retry(lambda: read_listings(gateway, page.goods, page.lower, page.upper, page.number))
                        skin_id = page.goods.skin.id
                        requests += 1
                        coverage.add(skin_id)
                        first_sides.setdefault(skin_id, page.side)
                        pages[skin_id].remove(page)
                        if more:
                            pages[skin_id].append(page.next(rows))
                        for row in rows:
                            order_id = row.listing.order_id
                            if order_id not in self._excluded and not self.buyer.store.order_handled(order_id):
                                candidates[order_id] = row
                    solve()
                    round_number += 1
                if retries:
                    notice = f"BUFF 限流 {retries} 次，已在冷却后续查"
            except BuffRateLimitError:
                notice = "BUFF 多次限流，已用查到的挂单计算"
            except SearchCancelled:
                cancelled = True
            if not cancelled and requests > last_solve:
                try:
                    solve()
                except SearchCancelled:
                    cancelled = True
            if cancelled:
                if solution_is_current(solution, candidates, len(fixed)):
                    notice = "搜索已停止，已保留找到的组合"
                    solution = Solution(solution.materials, solution.wear, False)
                else:
                    notice = "搜索已停止"
                    solution = Solution((), None, False)
            scope = {"candidate_count": len(candidates), "request_count": requests, "notice": notice,
                     "skin_count": len(skins), "covered_skin_count": len(coverage), "optimal": solution.optimal}
            if not solution.materials:
                return {**scope, "items": [], "target": target.name}
            recipe = Recipe(uuid4().hex, target, wear, precision, solution, len(fixed), receiver)
            inputs = [ResolvedInput(i, row.goods.name, row.wear_text, row.goods.skin, row.wear_item(),
                                    row.goods.variant, row.asset_id) for i, row in enumerate(solution.materials, 1)]
            contract = calculate_contract(inputs, database)
            self._recipe = recipe
            return {**scope, "id": recipe.id, "target": target.name, "wear": format(solution.wear, ".17g"),
                    "receiver": receiver,
                    "price_cents": sum(row.listing.price_cents for row in solution.materials[len(fixed):]),
                    "items": [{**row.public(), "paid": i < len(fixed)} for i, row in enumerate(solution.materials)],
                    "outcomes": [{"name": row["skin"]["name"], "percent": row["percent"], "wear": row["wear_text"]}
                                 for row in contract["outcomes"]]}
        except BuffAuthenticationError:
            self._expire_session()
            raise
        finally:
            self._finish()

    @staticmethod
    def _target(row: Material, receiver: str) -> dict:
        return {"goods_id": row.goods.id, "receiver_steam_id": receiver}

    def prepare(self, recipe_id: str, receiver: str) -> dict:
        self._start("prepare")
        try:
            self._review = None
            recipe = self._recipe
            if recipe is None or recipe.id != recipe_id:
                raise ValueError("当前配料结果已失效，请重新搜索")
            if recipe.receiver and recipe.receiver != receiver:
                raise ValueError("补单必须使用原收货账号")
            if (self.last_purchase() or {}).get("pending"):
                raise ValueError("上一组有订单待付款或核对，请先在「待付款或核对」中处理")
            gateway = self._gateway(self.buyer.config())
            self._load_accounts(gateway)
            account = next((row for row in self._accounts if row["steam_id"] == receiver), None)
            if account is None:
                raise ValueError("请选择当前 BUFF 会话绑定的 Steam 账号")
            rows = recipe.solution.materials[recipe.fixed_count:]
            groups: dict[str, list[Material]] = defaultdict(list)
            for row in rows:
                groups[row.goods.id].append(row)
            seeds = {}
            for group in groups.values():
                goods = group[0].goods
                ids = tuple(row.listing.order_id for row in group)
                latest, _ = read_listings(gateway, goods, goods.lower, goods.upper, 1, ids)
                published = {row.listing.order_id: row for row in latest}
                for row in group:
                    current = published.get(row.listing.order_id)
                    if (current is None or (current.listing, current.asset_id) != (row.listing, row.asset_id)
                            or (current.paint_seed is not None and row.paint_seed is not None and current.paint_seed != row.paint_seed)
                            or self.buyer.store.order_handled(row.listing.order_id)):
                        self._excluded.add(row.listing.order_id)
                        raise ValueError(f"挂单 {row.goods.name} 已变更或售出，请重新搜索")
                    if current.paint_seed is not None:
                        seeds[row.listing.order_id] = current.paint_seed
            payments = []
            for row in rows:
                try:
                    payments.append(gateway.purchase_options(self._target(row, receiver), row.listing))
                except BuffCandidateUnavailable as exc:
                    self._excluded.add(row.listing.order_id)
                    raise BuffCandidateUnavailable(f"{row.goods.name}：{exc}。可重新搜索其他挂单。") from exc
            confirmed_materials = recipe.solution.materials[:recipe.fixed_count] + tuple(
                replace(row, paint_seed=seeds.get(row.listing.order_id, row.paint_seed)) for row in rows
            )
            verified_recipe = replace(recipe, solution=replace(recipe.solution, materials=confirmed_materials))
            review = Review(uuid4().hex, verified_recipe, receiver, gateway, tuple(payments), time.monotonic() + PREVIEW_LIFETIME)
            self._review = review
            return {"token": review.token, "price_cents": review.total, "count": len(rows), "receiver": receiver,
                    "label": account["label"], "seconds": PREVIEW_LIFETIME,
                    "items": [{"name": row.goods.name, "wear": row.wear_text,
                               "methods": [{"code": plan.pay_method, "name": plan.method_name,
                                            "price_cents": plan.final_price_cents} for plan in options]}
                              for row, options in zip(rows, review.payments, strict=True)]}
        except BuffAuthenticationError:
            self._expire_session()
            raise
        finally:
            self._finish()

    def _check_orders(self, gateway: BuffGateway, order_ids: dict[str, str], receiver: str, *,
                      wait_for_payment: bool, required_bill: str = "") -> tuple[set[str], set[str]]:
        deadline = time.monotonic() + 15
        confirmed: set[str] = set()
        closed: set[str] = set()
        while outstanding := order_ids.keys() - confirmed - closed:
            url = BILL_ORDER_INFO_URL + "?" + urlencode({"bill_orders": ",".join(sorted(outstanding))})
            result = gateway._ok(gateway.request_json(url, referer=BUY_HISTORY), "交易订单查询")
            items = result.get("items")
            if not isinstance(items, list):
                raise ValueError("BUFF 未返回交易订单列表")
            paying = False
            matched = set()
            for order in items:
                order_id = str(order.get("id"))
                if (order_id not in outstanding or str(order.get("buyer_steamid")) != receiver
                        or order.get("game") != "csgo" or str(order.get("sell_order_id")) != order_ids[order_id]):
                    continue
                matched.add(order_id)
                state, mode, progress = order.get("state"), order.get("mode"), order.get("progress")
                if state in {"FAIL", "CANCELLED", "CANCELED", "CLOSED"} or progress in {104, 105, 106}:
                    closed.add(order_id)
                elif state == "SUCCESS" or (mode in BUYER_MODES and progress != 309 and order.get("is_seller_asked_to_send_offer") is not True
                        and order.get("type") != 6 and (progress == 305 or mode == 5 and state == "TO_DELIVER")):
                    confirmed.add(order_id)
                elif state == "PAYING" or progress in {102, 103}:
                    paying = True
            if required_bill in outstanding and required_bill not in matched:
                raise ValueError("BUFF 未返回与此挂单和收货账号匹配的交易订单，请核对订单号")
            if not wait_for_payment or not paying or time.monotonic() >= deadline or self._stop.wait(1):
                break
        return confirmed, closed

    def _settle_purchase(self, gateway: BuffGateway, journal: dict, pending: list[dict], *,
                         problem: str = "", wait_for_payment: bool = False, required_bill: str = "",
                         latest: bool = True) -> dict:
        store = self.buyer.store
        known_ids = {row["bill_id"]: row["order_id"] for row in pending if row.get("bill_id")}
        confirmed, closed = set(), set()
        if known_ids:
            try:
                confirmed, closed = self._check_orders(gateway, known_ids, journal["receiver"],
                                                       wait_for_payment=wait_for_payment, required_bill=required_bill)
            except ValueError as exc:
                if isinstance(exc, BuffAuthenticationError):
                    self._expire_session()
                if required_bill:
                    raise
                problem = problem or str(exc)
        paid = [row for row in pending if row.get("bill_id") in confirmed]
        settled = confirmed | closed
        unknown = [row for row in pending if row.get("bill_id") not in settled]
        journal["orders"].extend(paid)
        journal["pending"] = unknown
        journal["uncertain"] = unknown[0] if unknown else None
        messages = [problem] if problem else []
        if closed:
            journal.setdefault("closed", []).extend(row for row in pending if row.get("bill_id") in closed)
            messages.append(f"{len(closed)} 笔订单已关闭")
        if unknown:
            messages.append(f"还有 {len(unknown)} 笔订单待付款或核对，请查看 BUFF 购买记录")
        elif journal["orders"]:
            messages.append("请在 BUFF 手机端购买记录中手动发送报价")
        journal["message"] = "。".join(messages) or "本轮没有提交订单"
        store.finish_recipe_orders([row["order_id"] for row in paid], journal,
                                   closed_order_ids=[known_ids[bill_id] for bill_id in closed], latest=latest)
        for row in paid:
            store.event("info", f"BUFF 配料已购买 {row['name']} · {row['order_id']} · 交易订单 {row['bill_id']}")
        return journal

    def recheck_purchase(self, *, record_id: str = "", order_id: str = "", bill_id: str = "",
                         confirmed_absent: bool = False) -> dict:
        self._start("recheck")
        try:
            journal = self.last_purchase() or {}
            latest = not record_id or record_id == journal.get("record_id")
            if not latest:
                journal = self.buyer.store.pending_recipe(record_id)
            pending = journal.get("pending", [])
            bill_id = bill_id.strip()
            if order_id or bill_id or confirmed_absent:
                row = next((r for r in pending if r["order_id"] == order_id), None)
                if not record_id or not row or row.get("bill_id"):
                    raise ValueError("该挂单已处理或不属于当前待核对批次，请刷新")
                if confirmed_absent and not bill_id:
                    # The user found no bill. Keep the listing blocked against
                    # automatic retries even if a delayed order appears later.
                    pending.remove(row)
                    journal.setdefault("closed", []).append({**row, "confirmed_absent": True})
                    journal["uncertain"] = pending[0] if pending else None
                    journal["message"] = "已记录人工核实未生成订单。该挂单不会自动重试。"
                    self.buyer.store.save_recipe_progress(journal, latest=latest)
                    return journal
                if confirmed_absent or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", bill_id):
                    raise ValueError("请填写 BUFF 官方购买记录中的交易订单号")
                if any(r.get("bill_id") == bill_id for r in pending + journal["orders"] + journal.get("closed", [])):
                    raise ValueError("该交易订单号已关联其他挂单")
                # Only persist this provisional ID once BUFF confirms its identity.
                row["bill_id"] = bill_id
            if not any(row.get("bill_id") for row in pending):
                raise ValueError("请先补录交易订单号" if pending else "没有可以核对付款的订单")
            return self._settle_purchase(self._gateway(self.buyer.config()), journal, pending,
                                         required_bill=bill_id, latest=latest)
        finally:
            self._finish()

    def purchase(self, token: str, *, pay_methods: list[int] | None = None,
                 progress: Callable[[str], None] = lambda _message: None) -> dict:
        self._start("purchase")
        try:
            review = self._review
            if review is None or review.token != token or time.monotonic() >= review.expires_at:
                raise ValueError("购买预检已失效，请重新预检并确认")
            if pay_methods is None:
                defaults = [options[0] for options in review.payments]
                if any(not plan.uses_buff_funds for plan in defaults):
                    raise ValueError("请确认每件材料的支付方式后再下单")
                pay_methods = [plan.pay_method for plan in defaults]
            if not isinstance(pay_methods, list) or len(pay_methods) != len(review.payments):
                raise ValueError("请为每件材料选择一种预检提供的支付方式")
            payments: list[PurchasePlan] = []
            for code, options in zip(pay_methods, review.payments, strict=True):
                payment = next((plan for plan in options if plan.pay_method == code), None) if type(code) is int else None
                if payment is None:
                    raise ValueError("预检没有提供所选的支付方式")
                payments.append(payment)
            self._review = None
            self._recipe = None
            recipe, receiver = review.recipe, review.receiver
            previous = self.last_purchase()
            if previous and previous.get("pending"):
                raise ValueError("上一组有订单待核对，已停止下单")
            journal = previous if recipe.fixed_count else None
            if recipe.fixed_count and (
                not journal or journal["receiver"] != receiver
                or [r["order_id"] for r in journal["orders"]] != [
                    row.listing.order_id for row in recipe.solution.materials[:recipe.fixed_count]
                ]
            ):
                raise ValueError("已购材料发生变化，请重新搜索补齐方案")
            if journal is None:
                prefix = "StatTrak™ " if recipe.solution.materials[0].goods.variant == "StatTrak™" else ""
                journal = {"name": prefix + recipe.target.name, "target_wear": recipe.target_wear,
                           "precision": recipe.precision, "receiver": receiver, "orders": [], "uncertain": None}
            store = self.buyer.store
            journal.setdefault("record_id", recipe.id)
            journal.setdefault("created_at", store.now())
            journal.setdefault("receiver_label", next((a["label"] for a in self._accounts if a["steam_id"] == receiver), receiver))
            rows = recipe.solution.materials[recipe.fixed_count:]
            # Persist the complete reviewed combination before the first network call.
            # A later repair can reuse a closed listing, so scope attempts to this plan.
            planned = [
                {**row.public(), "skin_id": row.goods.skin.id, "variant": row.goods.variant,
                 "asset_id": row.asset_id, "paint_seed": row.paint_seed, "price_cents": payment.final_price_cents,
                 "payment_method": payment.method_name, "plan_id": recipe.id}
                for row, payment in zip(rows, payments, strict=True)
            ]
            journal.setdefault("plans", []).append({
                "created_at": store.now(), "repair": bool(recipe.fixed_count),
                "items": [*journal["orders"], *planned],
            })
            store.save_recipe_progress(journal)
            pending = []
            checkouts = []
            problem = ""
            for index, (row, payment) in enumerate(zip(rows, payments, strict=True), 1):
                if self._stop.is_set():
                    problem = "已停止提交剩余挂单"
                    break
                progress(f"提交整组购买 · {index}/{len(rows)} · {row.goods.name}")
                attempt = planned[index - 1].copy()
                if not store.claim_recipe_order(row.listing.order_id, {**journal, "pending": [*pending, attempt],
                                                                     "uncertain": attempt}):
                    problem = "挂单已提交过，已停止提交剩余挂单"
                    break
                pending.append(attempt)
                journal["pending"] = pending
                journal["uncertain"] = attempt
                try:
                    order = review.gateway.purchase(self._target(row, receiver), row.listing, payment)
                    if str(order.get("buyer_steamid")) != receiver or not order.get("id"):
                        raise ValueError("下单响应未核实交易订单或收货账号")
                    attempt["bill_id"] = str(order["id"])
                    if order.get("state") == "PAYING" and not payment.uses_buff_funds:
                        attempt["payment_pending"] = True
                    store.save_recipe_progress(journal)
                except (ValueError, TimeoutError) as exc:
                    if isinstance(exc, BuffAuthenticationError):
                        self._expire_session()
                    problem = str(exc)
                    store.event("error", f"BUFF 配料订单 {row.listing.order_id} 待核对：{exc}")
                    break
                timeout = order.get("pay_expire_timeout")
                if (order.get("state") == "PAYING" and isinstance(timeout, (int, float)) and timeout > 0
                        and not self._stop.is_set()):
                    try:
                        checkout = review.gateway.start_order_payment(attempt["bill_id"], referer=BUY_HISTORY)
                    except ValueError as exc:
                        if isinstance(exc, BuffAuthenticationError):
                            self._expire_session()
                        problem = str(exc)
                        break
                    if checkout:
                        attempt["payment_pending"] = True
                        checkouts.append({**checkout, "bill_id": attempt["bill_id"], "name": row.goods.name,
                                          "price_cents": payment.final_price_cents, "method": payment.method_name})
                        store.save_recipe_progress(journal)
            progress("核对已提交订单的付款状态…")
            result = self._settle_purchase(review.gateway, journal, pending, problem=problem, wait_for_payment=not checkouts)
            outstanding = {row.get("bill_id") for row in result["pending"]}
            checkouts = [checkout for checkout in checkouts if checkout["bill_id"] in outstanding]
            return {**result, "checkouts": checkouts} if checkouts else result
        finally:
            self._finish()
