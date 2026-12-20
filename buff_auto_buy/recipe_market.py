"""Find low-cost BUFF materials for same-collection ten-item contracts."""

from __future__ import annotations

import math
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from src.float_calculator import (
    SearchCancelled, WearItem, WearRanges, _normalized_item_value,
    _output_from_normalized_total, calculate_output_float, float32,
)
from src.skin_range_db import TRACKED, SkinRecord, normalize_skin_name, skin_variant

from .service import BuffGateway, Listing, cents

BUFF = "https://buff.163.com"
BUY_HISTORY = f"{BUFF}/market/buy_order/history?game=csgo"
BUYER_MODES = {5, 8}
EXTERIORS = (
    ("崭新出厂", 0.0, 0.07), ("略有磨损", 0.07, 0.15),
    ("久经沙场", 0.15, 0.38), ("破损不堪", 0.38, 0.45), ("战痕累累", 0.45, 1.0),
)
EXTERIOR = re.compile(r"\s*[（(](崭新出厂|略有磨损|久经沙场|破损不堪|战痕累累)[）)]\s*$")


@dataclass(frozen=True)
class Goods:
    id: str
    name: str
    skin: SkinRecord
    variant: str
    lower: float
    upper: float
    floor_cents: int


@dataclass(frozen=True)
class Material:
    goods: Goods
    listing: Listing
    asset_id: str
    wear_text: str
    paint_seed: int | None = None

    def wear_item(self) -> WearItem:
        skin = self.goods.skin
        return WearItem(self.wear_text, float32(self.listing.wear), skin.name,
                        float32(skin.minimum), float32(skin.maximum))

    def public(self) -> dict:
        return {"name": self.goods.name, "wear": self.wear_text, "goods_id": self.goods.id,
                "order_id": self.listing.order_id, "price_cents": self.listing.price_cents,
                "url": f"{BUFF}/goods/{self.goods.id}"}


def discover_goods(gateway: BuffGateway, skin: SkinRecord, stattrak: bool, *,
                   request: Callable[[str], Any] | None = None) -> list[Goods]:
    result = {}
    read = request or gateway.request_json
    finish = skin.name.partition("|")[2].strip() or skin.name
    for page in range(1, 4):
        query = urlencode({"game": "csgo", "search": finish, "page_num": page})
        data = gateway._ok(read(f"{BUFF}/api/market/goods?{query}"), "BUFF 商品搜索")
        if not isinstance(data.get("items"), list):
            raise ValueError("BUFF 商品搜索未返回商品列表")
        for item in data["items"]:
            name = str(item.get("name") or "")
            market_name = str(item.get("market_hash_name") or "").strip().casefold()
            souvenir = market_name.startswith("souvenir ")
            tracked = market_name.startswith(("stattrak ", "stattrak™ "))
            if not market_name or tracked != stattrak:
                continue
            # Never let a conflicting localized label select the wrong order.
            variant = TRACKED if tracked else "纪念品" if souvenir else "普通"
            if skin_variant(name) not in ("普通", variant):
                continue
            exterior = EXTERIOR.search(name)
            if exterior is None or normalize_skin_name(name).casefold() != normalize_skin_name(skin.name).casefold():
                continue
            goods_id = str(item.get("id") or "")
            if not goods_id.isdigit():
                continue
            _, low, high = next(row for row in EXTERIORS if row[0] == exterior[1])
            try:
                floor = max(0, cents(item.get("sell_min_price") or 0))
            except (ValueError, TypeError, OverflowError):
                floor = 0
            result[goods_id] = Goods(goods_id, name, skin, variant, max(low, skin.minimum), min(high, skin.maximum), floor)
        total_pages = int(data.get("total_page") or 1)
        if page >= total_pages:
            break
    return list(result.values())


def read_listings(gateway: BuffGateway, goods: Goods, low: float, high: float, page: int,
                  order_ids: tuple[str, ...] = ()) -> tuple[list[Material], bool]:
    params = {"game": "csgo", "goods_id": goods.id, "allow_tradable_cooldown": 0}
    if order_ids:
        params["order_ids"] = ",".join(order_ids)
        params["appid"] = 730
    else:
        params.update(page_num=page, sort_by="price.asc", mode="", exclude_current_user=1,
                      min_paintwear=f"{low:.9f}", max_paintwear=f"{high:.9f}")
    url = f"{BUFF}/api/market/goods/sell_order?{urlencode(params)}"
    data = gateway._ok(gateway.request_json(url, referer=f"{BUFF}/goods/{goods.id}"), "BUFF 在售查询")
    if not isinstance(data.get("items"), list):
        raise ValueError("BUFF 在售查询未返回挂单列表")
    results = []
    for item in data["items"]:
        asset = item.get("asset_info") or {}
        order = str(item.get("id") or "")
        asset_id = str(asset.get("assetid") or "")
        if (not order or not asset_id or str(item.get("goods_id")) != goods.id
                or item.get("mode") not in BUYER_MODES or asset.get("has_tradable_cooldown") is True
                or (order_ids and order not in order_ids)):
            continue
        try:
            wear_text = str(asset["paintwear"])
            wear = float(wear_text)
            price = cents(item["price"])
        except (KeyError, ValueError, TypeError, OverflowError):
            continue
        if not math.isfinite(wear) or not low - 5e-9 <= wear <= high + 5e-9 or price <= 0:
            continue
        # The filtered endpoint can omit channel data; the payment preview decides.
        raw_seed = (asset.get("info") or {}).get("paintseed")
        seed = int(raw_seed) if str(raw_seed).isascii() and str(raw_seed).isdigit() else None
        results.append(Material(goods, Listing(order, price, wear), asset_id, wear_text, seed))
    return results, page < int(data.get("total_page") or 1)


@dataclass(frozen=True)
class Solution:
    materials: tuple[Material, ...]
    wear: float | None
    optimal: bool


def solve_materials(materials: Sequence[Material], lower: float, upper: float, ranges: WearRanges,
                    *, fixed: Sequence[Material] = (), timeout: float = 6.0,
                    stopped: Callable[[], bool] = lambda: False, price_limit: int | None = None) -> Solution:
    """Price branch-and-bound using exact staged float32 sums for complete combinations."""
    fixed_assets = {material.asset_id for material in fixed}
    ordered = sorted(materials, key=lambda material: (material.listing.price_cents, material.listing.order_id))
    seen = set(fixed_assets)
    candidates = []
    for material in ordered:
        if material.asset_id not in seen:
            seen.add(material.asset_id)
            candidates.append(material)
    needed = 10 - len(fixed)
    length = len(candidates)
    if not 0 <= needed <= length:
        return Solution((), None, True)
    if stopped():
        raise SearchCancelled("配料搜索已停止")
    deadline = time.monotonic() + timeout
    values = [_normalized_item_value(material.wear_item(), ranges) for material in candidates]
    # Bounds enclose the real-valued suffix sums for each remaining item count.
    # Ten binary32 additions over values around [0, 1] can shift a sum by at most 10 half-ULPs.
    epsilon = 11 * 2.0 ** -21
    low_sums = [[0.0] + [math.inf] * needed for _ in range(length + 1)]
    high_sums = [[0.0] + [-math.inf] * needed for _ in range(length + 1)]
    costs = [0]
    for material in candidates:
        costs.append(costs[-1] + material.listing.price_cents)
    for index in range(length - 1, -1, -1):
        for count in range(1, min(needed, length - index) + 1):
            low_sums[index][count] = min(low_sums[index + 1][count], values[index] + low_sums[index + 1][count - 1])
            high_sums[index][count] = max(high_sums[index + 1][count], values[index] + high_sums[index + 1][count - 1])
    if not needed:
        wear = calculate_output_float((material.wear_item() for material in fixed), ranges)
        return Solution(tuple(fixed), wear, True) if lower <= wear < upper else Solution((), None, True)
    lead = 0.0
    for material in fixed:
        lead = float32(lead + _normalized_item_value(material.wear_item(), ranges))
    best_cost = price_limit + 1 if price_limit is not None else math.inf
    best: tuple[Material, ...] = ()
    output = None
    chosen: list[int] = []
    visits = 0

    def search(start: int, count: int, total: float, cost: int) -> None:
        nonlocal visits, best, best_cost, output
        visits += 1
        if visits % 512 == 1:
            if stopped():
                raise SearchCancelled("配料搜索已停止")
            if time.monotonic() >= deadline:
                raise TimeoutError
        if not count:
            wear = _output_from_normalized_total(total, 10, ranges)
            if lower <= wear < upper:
                best_cost, output = cost, wear
                best = tuple(fixed) + tuple(candidates[i] for i in chosen)
            return
        if cost + costs[start + count] - costs[start] >= best_cost:
            return
        low = float32(total + low_sums[start][count] - epsilon)
        high = float32(total + high_sums[start][count] + epsilon)
        if _output_from_normalized_total(low, 10, ranges) >= upper or _output_from_normalized_total(high, 10, ranges) < lower:
            return
        for index in range(start, length - count + 1):
            if cost + costs[index + count] - costs[index] >= best_cost:
                break
            chosen.append(index)
            search(index + 1, count - 1, float32(total + values[index]), cost + costs[index + 1] - costs[index])
            chosen.pop()

    try:
        search(0, needed, lead, 0)
    except TimeoutError:
        return Solution(best, output, False)
    return Solution(best, output, True)
