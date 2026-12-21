"""Precision, account review and partial orders for BUFF trade-up materials."""

from __future__ import annotations

from itertools import combinations
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

import pytest

from buff_auto_buy.recipe_market import Goods, Material, Solution, read_listings, solve_materials
from buff_auto_buy.recipe_search import ABOVE, BELOW, listing_pages, next_round, refine_solution
from buff_auto_buy.recipe_service import Recipe, RecipeService
from buff_auto_buy.service import (
    DEFAULT_CONFIG, BuffAuthenticationError, BuffCandidateUnavailable, BuffGateway, BuffRateLimitError, BuyerService,
    BuffVerificationRequired, Listing, PurchasePlan,
)
from buff_auto_buy.store import Store
from src.float_calculator import calculate_output_float, parse_wear_ranges
from src.skin_range_db import SkinRangeDatabase

STEAM_ID = "76561198000000000"


@pytest.fixture
def catalog():
    database = SkinRangeDatabase()
    target = database.require_skin("M4A4 | 主机")
    skin = database.require_skin("新星 | 芯轴")
    goods = Goods("762078", "新星 | 芯轴 (久经沙场)", skin, "普通", 0.15, 0.38, 3)
    ranges = parse_wear_ranges(0, 1, target.minimum, target.maximum)
    return target, goods, ranges


@pytest.fixture
def store():
    with TemporaryDirectory() as directory:
        value = Store(Path(directory) / "recipe.db")
        try:
            yield value
        finally:
            value.close()


def material(goods, index, wear=0.2, price=3):
    return Material(goods, Listing(f"order-{index:02}", price, wear), f"asset-{index:02}", str(wear))


def test_search_matches_brute_force_with_paid_material_and_duplicate_asset(catalog):
    _, goods, ranges = catalog
    fixed = (material(goods, 30, 0.25),)
    items = [material(goods, i, 0.15 + (i % 9) * 0.01, 2 + i % 5) for i in range(13)]
    lower, upper = 0.194, 0.195
    expected = []
    for group in combinations(sorted(items, key=lambda row: (row.listing.price_cents, row.listing.order_id)), 9):
        wear = calculate_output_float((row.wear_item() for row in (*fixed, *group)), ranges)
        if lower <= wear < upper:
            expected.append(sum(row.listing.price_cents for row in group))
    result = solve_materials([*items, items[0], *fixed], lower, upper, ranges, fixed=fixed)
    assert result.optimal and lower <= result.wear < upper
    assert len({row.asset_id for row in result.materials}) == 10
    assert result.materials[0] is fixed[0]
    assert sum(row.listing.price_cents for row in result.materials[1:]) == min(expected)


def test_listing_requires_supported_order_mode_and_explicit_range(catalog):
    _, goods, _ = catalog
    row = {"id": "market-order", "goods_id": 762078, "price": "0.03", "mode": 5,
           "asset_info": {"assetid": "market-asset", "paintwear": "0.201"}}
    gateway = MagicMock(spec=BuffGateway)
    gateway._ok.side_effect = BuffGateway._ok
    gateway.request_json.return_value = {"code": "OK", "data": {"items": [row,
        {**row, "mode": 2}, {**row, "asset_info": {"assetid": "other", "paintwear": "0.23"}}], "total_page": 2}}
    rows, more = read_listings(gateway, goods, 0.19, 0.21, 1)
    assert more and len(rows) == 1 and rows[0].listing.order_id == "market-order"
    assert "min_paintwear=0.190000000" in gateway.request_json.call_args.args[0]


def test_review_uses_final_prices_and_purchase_stops_on_uncertain_response(catalog, store):
    target, goods, _ = catalog
    rows = tuple(material(goods, i) for i in range(10))
    service = RecipeService(BuyerService(store))
    service.buyer.add_account("Receiver", STEAM_ID)
    service._recipe = Recipe("draft", target, "0.2", "1e-8", Solution(rows, 0.2, True), 0, "")
    gateway = MagicMock(spec=BuffGateway)
    gateway.bound_steam_accounts.return_value = [{"label": "Bound", "steam_id": STEAM_ID}]
    gateway.purchase_options.return_value = (PurchasePlan(4, 100, "preview-token", ""),)
    gateway.purchase.side_effect = [{"id": "bill-1", "buyer_steamid": STEAM_ID}, ValueError("timeout")]
    gateway._ok.side_effect = BuffGateway._ok
    gateway.request_json.return_value = {"code": "OK", "data": {"items": [{"id": "bill-1", "buyer_steamid": STEAM_ID, "sell_order_id": "order-00",
                              "game": "csgo", "mode": 5, "state": "TO_DELIVER", "progress": 305}]}}
    listing_lookup = lambda _g, _goods, _low, _high, _page, order_ids: (
        [row for row in rows if row.listing.order_id in order_ids], False)
    with patch.object(service, "_gateway", return_value=gateway), patch(
            "buff_auto_buy.recipe_service.read_listings", side_effect=listing_lookup):
        review = service.prepare("draft", STEAM_ID)
        assert review["count"] == 10 and review["price_cents"] == 40
        gateway.purchase.assert_not_called()
        with pytest.raises(ValueError, match="预检已失效"):
            service.purchase("wrong-token")
        record = service.purchase(review["token"])
    assert [row["bill_id"] for row in record["orders"]] == ["bill-1"]
    assert record["uncertain"]["order_id"] == rows[1].listing.order_id
    assert service.last_purchase() == record
    assert store.order_handled(rows[0].listing.order_id) and store.order_handled(rows[1].listing.order_id)
    assert not store.order_handled(rows[2].listing.order_id)
    assert store.reserved_cents() == 0
    gateway.inventory_count.assert_not_called()
    assert gateway.purchase.call_count == 2
    gateway.request_seller_offer.assert_not_called()
    with pytest.raises(ValueError, match="预检已失效"):
        service.purchase(review["token"])


def test_payment_recheck_rejects_seller_delivery(store):
    service = RecipeService(BuyerService(store))
    gateway = MagicMock(spec=BuffGateway)
    gateway._ok.side_effect = BuffGateway._ok
    gateway.request_json.return_value = {"code": "OK", "data": {"items": [{"id": "bill-1", "buyer_steamid": STEAM_ID, "sell_order_id": "order-00",
                              "game": "csgo", "mode": 2, "state": "TO_DELIVER", "progress": 309}]}}
    assert service._check_orders(gateway, {"bill-1": "order-00"}, STEAM_ID, wait_for_payment=False) == (set(), set())


def test_buff_binding_explains_steam_verification_before_saving(store):
    service = RecipeService(BuyerService(store))
    with patch.object(BuffGateway, "request_json", return_value={"code": "SMS Logged In Needs Verification"}):
        with pytest.raises(BuffVerificationRequired) as exc:
            service.save_cookie("session=test; csrf_token=test")
    message = str(exc.value)
    assert "短信" not in message
    assert all(step in message for step in ("打开 BUFF 验证", "任选一件商品", "「购买」", "登录绑定的 Steam 账号", "无需下单或付款"))
    assert not store.has_cookie()


def test_bound_account_selection_and_session_expiry(store):
    with patch.object(store, "has_cookie", return_value=True):
        service = RecipeService(BuyerService(store))
        gateway = MagicMock(spec=BuffGateway)
        accounts = [{"label": "First", "steam_id": STEAM_ID}, {"label": "Next", "steam_id": "76561198000000001"}]
        gateway.bound_steam_accounts.side_effect = [accounts, BuffAuthenticationError("Login Required")]
        with patch.object(service, "_gateway", return_value=gateway):
            assert service.refresh_receivers()["accounts"] == accounts
            with pytest.raises(ValueError, match="绑定"):
                service.select_receiver("76561198000000099")
            service.select_receiver(accounts[1]["steam_id"])
            assert service.status()["receiver"] == accounts[1]["steam_id"]
            expired = service.refresh_receivers(force=True)
            assert expired["session"] == "expired" and not expired["accounts"] and not expired["receiver"]


def test_group_submits_every_approved_listing_then_checks_orders_together(catalog, store):
    target, goods, _ = catalog
    rows = tuple(material(goods, i) for i in range(10))
    service = RecipeService(BuyerService(store))
    service._recipe = Recipe("draft", target, "0.2", "1e-8", Solution(rows, 0.2, True), 0, "")
    gateway = BuffGateway(store, DEFAULT_CONFIG, cookie_header="")
    pay_methods = [101, *([87, 100] * 4), 101]
    previews = [{"code": "OK", "data": {"pay_methods": [
        {"name": "支付宝支付", "value": 49, "enough": True, "btn_clickable": True},
        {"name": "BUFF可用资金", "value": code, "enough": True, "btn_clickable": True,
         "price_with_pay_fee": "0.04", "passback_params": f"preview-{i:02}"},
    ]}} for i, code in enumerate(pay_methods)]
    purchases = [{"code": "OK", "data": {"id": f"bill-{i:02}", "buyer_steamid": STEAM_ID}} for i in range(10)]
    confirmation = {"code": "OK", "data": {"items": [
        {"id": f"bill-{i:02}", "sell_order_id": row.listing.order_id, "buyer_steamid": STEAM_ID,
         "game": "csgo", "mode": 5, "state": "TO_DELIVER", "progress": 305} for i, row in enumerate(rows)]}}
    with (
        patch.object(service, "_gateway", return_value=gateway),
        patch.object(gateway, "bound_steam_accounts", return_value=[{"label": "Bound", "steam_id": STEAM_ID}]),
        patch.object(gateway, "request_json", side_effect=[*previews, *purchases, confirmation]) as request,
        patch("buff_auto_buy.recipe_service.read_listings", return_value=(rows, False)) as lookup,
    ):
        review = service.prepare("draft", STEAM_ID)
        lookup.assert_called_once()
        assert request.call_count == 10
        assert all(len(call.args) == 1 for call in request.call_args_list)
        record = service.purchase(review["token"])
    assert [row["order_id"] for row in record["orders"]] == [row.listing.order_id for row in rows]
    assert not record["uncertain"] and store.reserved_cents() == 0
    assert request.call_count == 21
    submitted = [call.args[1] for call in request.call_args_list[10:20]]
    assert [body["pay_method"] for body in submitted] == pay_methods
    assert [body["passback_params"] for body in submitted] == [f"preview-{i:02}" for i in range(10)]
    assert "bill_order/batch/info" in request.call_args.args[0]


@pytest.mark.parametrize("overrides", [
    {"value": 0},
    {"name": "支付宝支付"},
    {"enough": False},
    {"btn_clickable": False},
])
def test_preview_rejects_unapproved_or_unavailable_funds(catalog, store, overrides):
    _, goods, _ = catalog
    row = material(goods, 1)
    gateway = BuffGateway(store, DEFAULT_CONFIG, cookie_header="")
    method = {"name": "BUFF可用资金", "value": 87, "enough": True, "btn_clickable": True,
              "price_with_pay_fee": "0.03", "passback_params": "preview-params", **overrides}
    with patch.object(gateway, "request_json", return_value={"code": "OK", "data": {"pay_methods": [method]}}):
        with pytest.raises(BuffCandidateUnavailable):
            gateway.purchase_preview(RecipeService._target(row, STEAM_ID), row.listing)


def test_explicit_external_payment_is_reconciled_after_checkout(catalog, store):
    target, goods, _ = catalog
    row = material(goods, 1)
    service = RecipeService(BuyerService(store))
    service._recipe = Recipe("draft", target, "0.2", "1e-8", Solution((row,), 0.2, True), 0, "")
    gateway = BuffGateway(store, DEFAULT_CONFIG, cookie_header="")
    wallet = {"name": "BUFF可用资金", "value": 101, "enough": True, "btn_clickable": True,
              "price_with_pay_fee": "0.03", "passback_params": "wallet-params"}
    provider = {**wallet, "name": "微信支付", "value": 6, "price_with_pay_fee": "0.04", "passback_params": "wechat-params"}
    paying = {"id": "bill-1", "buyer_steamid": STEAM_ID, "state": "PAYING", "pay_expire_timeout": 180,
              "game": "csgo", "mode": 5, "progress": 102, "sell_order_id": row.listing.order_id}
    responses = [
        {"code": "OK", "data": {"pay_methods": [provider, {**wallet, "free_password": False}, wallet]}},
        {"code": "OK", "data": paying},
        {"code": "OK", "data": {"buff_pay_channel": "wechatpay", "elements": {"url": "weixin://wxpay/bizpayurl?pr=mock"}}},
        {"code": "OK", "data": {"items": [paying]}},
        {"code": "OK", "data": {"items": [{**paying, "state": "TO_DELIVER", "progress": 305}]}},
    ]
    with (
        patch.object(service, "_gateway", return_value=gateway),
        patch.object(gateway, "bound_steam_accounts", return_value=[{"label": "Bound", "steam_id": STEAM_ID}]),
        patch.object(gateway, "request_json", side_effect=responses) as request,
        patch("buff_auto_buy.recipe_service.read_listings", return_value=([row], False)),
    ):
        review = service.prepare("draft", STEAM_ID)
        assert [method["code"] for method in review["items"][0]["methods"]] == [101, 6]
        with pytest.raises(ValueError, match="预检没有提供"):
            service.purchase(review["token"], pay_methods=[49])
        assert request.call_count == 1
        result = service.purchase(review["token"], pay_methods=[6])
        assert not result["orders"] and result["uncertain"]["bill_id"] == "bill-1"
        assert result["checkouts"][0]["qr"].startswith("iVBORw0KGgo")
        assert "checkouts" not in service.last_purchase()
        body = request.call_args_list[1].args[1]
        assert body["pay_method"] == 6 and body["passback_params"] == "wechat-params"
        assert body["price"] == 0.03 and body["hide_non_epay"] is False
        assert "page_pay?bill_order_id=bill-1" in request.call_args_list[2].args[0]
        result = service.recheck_purchase()
    assert not result["uncertain"] and result["orders"][0]["bill_id"] == "bill-1"
    assert len(store.recipe_history()) == 1


def test_listing_rounds_cover_each_skin_and_then_query_the_opposite_side(catalog):
    _, goods, _ = catalog
    items = [replace(goods, id=str(i), skin=replace(goods.skin, id=str(i)), floor_cents=i) for i in range(7)]
    pages = listing_pages(items, 0.4)
    first = next_round(pages, 0, 0.4, (), {})
    assert len({page.goods.skin.id for page in first}) == 7
    assert [page.side for page in first] == [BELOW, ABOVE, BELOW, ABOVE, BELOW, ABOVE, BELOW]
    first_sides = {page.goods.skin.id: page.side for page in first}
    for page in first:
        pages[page.goods.skin.id].remove(page)
        pages[page.goods.skin.id].append(page.next(()))
    second = next_round(pages, 1, 0.4, (), first_sides)
    assert len({page.goods.skin.id for page in second}) == 7
    assert all(page.side == -first_sides[page.goods.skin.id] and page.number == 1 for page in second)
    mostly_high = [material(goods, i, 0.22) for i in range(10)]
    third = next_round(pages, 2, 0.4, mostly_high, first_sides)
    assert all(page.side == BELOW for page in third)


def test_refinement_keeps_incumbent_on_timeout_and_drops_changed_quotes(catalog):
    _, goods, ranges = catalog
    rows = tuple(material(goods, i) for i in range(10))
    previous = Solution(rows, 0.2, False)
    candidates = {row.listing.order_id: row for row in rows}
    with patch('buff_auto_buy.recipe_search.solve_materials', return_value=Solution((), None, False)) as solve:
        repeated = refine_solution(candidates, previous, 0.19, 0.21, ranges, (), lambda: False)
        assert repeated == previous and solve.call_args.kwargs['price_limit'] == 29
        candidates[rows[0].listing.order_id] = material(goods, 0, price=10)
        changed = refine_solution(candidates, previous, 0.19, 0.21, ranges, (), lambda: False)
        assert not changed.materials and solve.call_args.kwargs['price_limit'] is None


def test_search_resumes_the_same_page_and_keeps_previous_candidates_after_rate_limit(store):
    database = SkinRangeDatabase()
    service = RecipeService(BuyerService(store))
    requested = []
    progress = []

    def discover(_gateway, skin, _stattrak, *, request):
        return [Goods(skin.id, skin.name, skin, '普通', skin.minimum, skin.maximum, 3)]

    def read(_gateway, goods, lo, hi, number):
        requested.append((goods.skin.id, lo, hi, number))
        if len(requested) == 2:
            raise BuffRateLimitError('429', retry_after=0.001)
        return [material(goods, len(requested), (lo + hi) / 2)], False

    with patch.object(service, '_gateway'), patch('buff_auto_buy.recipe_service.discover_goods', side_effect=discover), \
            patch('buff_auto_buy.recipe_service.read_listings', side_effect=read), \
            patch('buff_auto_buy.recipe_service.SEARCH_REQUEST_INTERVAL', 0), \
            patch('buff_auto_buy.recipe_service.REQUEST_LIMIT', 5):
        result = service.search(database, 'M4A4 | 主机', '0.20000715', '1e-8', progress=progress.append)
    assert requested[1] == requested[2]
    assert len({p[0] for p in requested}) == result['covered_skin_count'] == result['skin_count'] == 5
    assert result['request_count'] == result['candidate_count'] == 5
    assert any('已保留 1 页、1 件候选' in line for line in progress)
    assert '已在冷却后续查' in result['notice']
