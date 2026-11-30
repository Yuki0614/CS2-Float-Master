"""Verify purchased combinations against the receiver's real CS2 inventory."""

from __future__ import annotations

import math
import secrets
import time
from dataclasses import dataclass
from threading import Lock
from typing import TYPE_CHECKING

from .float_calculator import float32
from .skin_range_db import SkinRangeDatabase

if TYPE_CHECKING:
    from .web_server import WebApplication


def match_purchased_materials(database: SkinRangeDatabase, orders: list[dict], inventory: list[dict]) -> list[dict]:
    """Identify exact materials after a trade can change their Steam asset IDs."""
    exact: dict[int, dict] = {}
    candidates: dict[int, list[dict]] = {}
    plans = []
    for index, row in enumerate(orders):
        skin = database.require_skin(row["skin_id"])
        if skin.def_index is None or skin.paint_index is None or row["variant"] not in {"普通", "纪念品", "StatTrak™"}:
            raise ValueError(f"材料 {row['name']} 缺少可核验的 GC 类型")
        wear = float32(float(row["wear"]))
        if not math.isfinite(wear):
            raise ValueError(f"材料 {row['name']} 磨损无效")
        seed = row.get("paint_seed")
        bought_id = str(row.get("asset_id") or "")
        matching = [item for item in inventory if item.get("def_index") == skin.def_index
                    and item.get("paint_index") == skin.paint_index
                    and bool(item.get("stattrak")) == (row["variant"] == "StatTrak™")
                    and (item.get("quality") == 12) == (row["variant"] == "纪念品")
                    and isinstance(item.get("wear"), (int, float)) and item["wear"] == wear
                    and (seed is None or item.get("paint_seed") == seed)]
        identity = [item for item in matching if bought_id and bought_id == str(item.get("id"))]
        if not identity and bought_id:
            identity = [item for item in matching if bought_id == str(item.get("original_id"))]
        if len(identity) > 1:
            raise ValueError(f"第 {index + 1} 件 {row['name']} 对应多个库存 ID，请核对库存")
        if identity:
            exact[index] = identity[0]
        elif seed is not None:
            candidates[index] = matching
        else:
            raise ValueError(f"第 {index + 1} 件 {row['name']} 在当前账号找不到原 ID，记录中缺少图案模板")
        plans.append({"name": skin.name, "wear": str(row["wear"]), "variant": row["variant"]})

    used = {str(item["id"]) for item in exact.values()}
    if len(used) != len(exact):
        raise ValueError("两笔购买对应了同一件库存饰品，请核对记录")
    for index, matching in candidates.items():
        available = [item for item in matching if str(item["id"]) not in used]
        if len(available) != 1:
            message = "尚未到账或库存中已找不到" if not available else "匹配到多件同磨损、同模板饰品"
            raise ValueError(f"第 {index + 1} 件 {orders[index]['name']} {message}，请核对库存")
        exact[index] = available[0]
        used.add(str(available[0]["id"]))
    for index, plan in enumerate(plans):
        item = exact[index]
        if item.get("trade_protected"):
            raise ValueError(f"第 {index + 1} 件 {orders[index]['name']} 仍在 Steam 交易保护期")
        plan.update(asset_id=str(item["id"]), casket_id=str(item.get("casket_id") or ""),
                    casket_name=str(item.get("casket_name") or ""))
    return plans


@dataclass(frozen=True)
class HistoryReview:
    token: str
    record_id: str
    receiver: str
    gc_token: str
    expires_at: float


class RecipeHistory:
    def __init__(self, app: WebApplication) -> None:
        self.app = app
        self.store = app.buyer.store
        self._lock = Lock()
        self._review: HistoryReview | None = None

    def _ready_receiver(self, receiver: str) -> dict:
        state = self.app.gc_status()
        accounts = [account for account in state.get("accounts", ()) if str(account.get("steam_id")) == receiver]
        if len(accounts) != 1:
            raise ValueError("请在 Steam GC 保存唯一匹配该收货 SteamID64 的账号")
        account = accounts[0]
        key = str(account["key"])
        if state.get("active_key") != key or state.get("phase") in {"disconnected", "error"}:
            state = self.app.gc_switch({"key": key})
        deadline = time.monotonic() + 30
        while state.get("active_key") == key:
            if state.get("phase") == "playing_blocked":
                raise ValueError("该账号正在其他 Steam 会话中运行 CS2，请关闭游戏后再执行")
            if state.get("phase") in {"guard", "error", "disconnected"}:
                raise ValueError("收货账号的 GC 未就绪，请在 Steam GC 完成登录后重试")
            if state.get("ready"):
                if str(state.get("steam_id")) != receiver:
                    raise ValueError("实际连接账号与购买记录的收货 SteamID64 不一致")
                return account
            if time.monotonic() >= deadline:
                raise ValueError("收货账号的 GC 未在 30 秒内就绪，请检查 Steam GC 登录")
            time.sleep(1)
            state = self.app.gc_status()
        raise ValueError("连接账号已变更，请重新核对记录")

    @staticmethod
    def _require_ready(record: dict) -> None:
        if record["craft_state"] != "ready":
            raise ValueError("该组合已经提交过 GC 汰换，请核对执行结果")
        orders = record.get("orders", [])
        if record.get("uncertain") or len(orders) != 10 or len({row.get("bill_id") for row in orders if row.get("bill_id")}) != 10:
            raise ValueError("记录需确认买齐 10 件材料后才能执行")

    def prepare(self, record_id: str) -> dict:
        if not self._lock.acquire(blocking=False):
            raise ValueError("已有购买记录正在核对或执行")
        try:
            self._review = None
            record = self.store.recipe_record(record_id)
            self._require_ready(record)
            receiver = record["receiver"]
            account = self._ready_receiver(receiver)
            snapshot = self.app._gc.request("/inventory-diagnosis", {"expected_steam_id": receiver})
            if str(snapshot.get("steam_id")) != receiver:
                raise ValueError("库存与购买记录的收货账号不一致")
            items = match_purchased_materials(self.app.database, record["orders"], snapshot["items"])
            prepared = self.app.prepare_gc({"items": items, "expected_steam_id": receiver})
            review = HistoryReview(secrets.token_urlsafe(24), record_id, receiver, prepared["token"], time.monotonic() + 180)
            self._review = review
            return {"token": review.token, "receiver": receiver, "account": account["label"], "items": items}
        finally:
            self._lock.release()

    def execute(self, token: str) -> dict:
        if not self._lock.acquire(blocking=False):
            raise ValueError("已有购买记录正在核对或执行")
        try:
            review = self._review
            if review is None or review.token != token or time.monotonic() >= review.expires_at:
                raise ValueError("确认已失效，请重新核对记录和库存")
            self._review = None
            record = self.store.recipe_record(review.record_id)
            self._require_ready(record)
            self._ready_receiver(review.receiver)
            submitted = False

            def claim() -> None:
                nonlocal submitted
                self.store.claim_recipe_craft(review.record_id)
                submitted = True

            try:
                result = self.app.gc_execute(review.gc_token, review.receiver, before_submit=claim)
            except Exception as error:
                if submitted:
                    self.store.finish_recipe_craft(review.record_id, "uncertain", {"error": str(error)})
                raise
            self.store.finish_recipe_craft(review.record_id, "completed", {
                "gained_items": result.get("gained_items", []), "gained_item_ids": result.get("gained_item_ids", []),
            })
            return result
        finally:
            self._lock.release()
