"""Offline reconciliation of interrupted BUFF purchases."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

import pytest

from buff_auto_buy.recipe_market import Goods, Material, Solution
from buff_auto_buy.recipe_service import Recipe, RecipeService
from buff_auto_buy.service import BuffGateway, BuyerService, Listing, PurchasePlan
from buff_auto_buy.store import RECIPE_JOURNAL, Store
from src.skin_range_db import SkinRangeDatabase


RECEIVER = "76561198000000000"
BILL = {"id": "B123", "buyer_steamid": RECEIVER, "sell_order_id": "sell-0",
        "game": "csgo", "state": "SUCCESS"}


@pytest.fixture
def store():
    with TemporaryDirectory() as directory:
        value = Store(Path(directory) / "recovery.db")
        try:
            yield value
        finally:
            value.close()


@pytest.fixture
def gateway():
    gateway = MagicMock(spec=BuffGateway)
    gateway.bound_steam_accounts.return_value = [{"label": "Bound", "steam_id": RECEIVER}]
    gateway.purchase_options.return_value = (PurchasePlan(4, 100, "preview", ""),)
    gateway._ok.side_effect = BuffGateway._ok
    gateway.request_json.return_value = {"code": "OK", "data": {"items": [BILL]}}
    with patch.object(RecipeService, "_gateway", return_value=gateway):
        yield gateway


def interrupted(store, gateway, *, partial=False):
    database = SkinRangeDatabase()
    goods = Goods("762078", "新星 | 芯轴 (久经沙场)", database.require_skin("新星 | 芯轴"), "普通", 0.15, 0.38, 3)
    rows = tuple(Material(goods, Listing(f"sell-{i}", 3, 0.2), f"asset-{i}", "0.2") for i in range(10))
    recipe = Recipe("batch", database.require_skin("M4A4 | 主机"), "0.2", "1e-8", Solution(rows, 0.2, True), 0, "")
    service = RecipeService(BuyerService(store))
    service._recipe = recipe
    gateway.purchase.side_effect = ([BILL] if partial else []) + [TimeoutError("timeout")]
    with patch("buff_auto_buy.recipe_service.read_listings", return_value=(rows, False)):
        review = service.prepare("batch", RECEIVER)
        journal = service.purchase(review["token"])
    assert journal["uncertain"]["order_id"] == ("sell-1" if partial else "sell-0")
    assert len(journal["orders"]) == int(partial)
    return recipe


def test_timeout_survives_restart_and_correct_bill_is_applied_once(store, gateway):
    recipe = interrupted(store, gateway)
    assert store.recipe_record("batch")["pending"][0]["order_id"] == "sell-0"
    with pytest.raises(ValueError, match="待核对"):
        store.delete_recipe_record("batch")
    store.close()
    restarted = Store(store.path)
    try:
        service = RecipeService(BuyerService(restarted))
        service._recipe = recipe
        with pytest.raises(ValueError, match="待付款或核对"):
            service.prepare("batch", RECEIVER)
        with pytest.raises(ValueError, match="补录"):
            service.recheck_purchase()
        args = dict(record_id="batch", order_id="sell-0", bill_id="B123")
        result = service.recheck_purchase(**args)
        assert not result["pending"] and not result["uncertain"]
        assert [row["bill_id"] for row in result["orders"]] == ["B123"]
        with pytest.raises(ValueError, match="已处理"):
            service.recheck_purchase(**args)
        assert restarted.recipe_record("batch")["orders"] == result["orders"]
        assert restarted.order_handled("sell-0")
        assert gateway.purchase.call_count == 1
    finally:
        restarted.close()


def test_full_plan_survives_partial_checkout_restart_and_repair(store, gateway):
    database = SkinRangeDatabase()
    goods = Goods("762078", "新星 | 芯轴 (久经沙场)", database.require_skin("新星 | 芯轴"), "普通", 0.15, 0.38, 3)
    rows = tuple(Material(goods, Listing(f"sell-{i}", 3, float(f"0.21234567890123{i}")),
                          f"asset-{i}", f"0.21234567890123{i}", i) for i in range(10))
    recipe = Recipe("first", database.require_skin("M4A4 | 主机"), "0.2", "1e-8", Solution(rows, 0.2, True), 0, "")
    service = RecipeService(BuyerService(store))
    service._recipe = recipe
    bills = [{**BILL, "id": f"B{i}", "sell_order_id": row.listing.order_id} for i, row in enumerate(rows)]
    gateway.purchase.side_effect = [*bills[:7], {**bills[7], "state": "PAYING", "pay_expire_timeout": 30}]
    gateway.start_order_payment.side_effect = ValueError("checkout unavailable")
    gateway.request_json.return_value = {"code": "OK", "data": {"items": bills[:4]}}
    with patch("buff_auto_buy.recipe_service.read_listings", return_value=(rows, False)):
        review = service.prepare("first", RECEIVER)
        assert store.recipe_history() == []
        service.purchase(review["token"])
    assert gateway.purchase.call_count == 8
    store.close()
    restarted = Store(store.path)
    try:
        first = restarted.recipe_record("first")
        plan, = first["plans"]
        assert [item["wear"] for item in plan["items"]] == [row.wear_text for row in rows]
        assert [item["paint_seed"] for item in plan["items"]] == list(range(10))
        assert all(item["price_cents"] == 4 and item["url"].endswith("/762078") for item in plan["items"])
        assert len(first["orders"]) == len(first["pending"]) == 4
        assert all(row["plan_id"] == "first" for row in first["orders"] + first["pending"])
        assert not any(restarted.order_handled(f"sell-{i}") for i in [8, 9])
        service = RecipeService(BuyerService(restarted))
        with pytest.raises(ValueError, match="待核对"):
            service._read_paid(database, first)
        gateway.request_json.return_value = {"code": "OK", "data": {"items": bills[4:8]}}
        settled = service.recheck_purchase()
        assert settled["plans"] == [plan]
        assert len(service._read_paid(database, settled)) == 8
        service._recipe = replace(recipe, id="repair", receiver=RECEIVER, fixed_count=8)
        gateway.purchase.side_effect = bills[8:]
        gateway.request_json.return_value = {"code": "OK", "data": {"items": bills[8:]}}
        with patch("buff_auto_buy.recipe_service.read_listings", return_value=(rows, False)):
            review = service.prepare("repair", RECEIVER)
            assert review["count"] == 2
            service.purchase(review["token"])
        record, = restarted.recipe_history()
        assert record["plans"][0] == plan and record["plans"][1]["repair"]
        assert [item["plan_id"] for item in record["plans"][1]["items"]] == ["first"] * 8 + ["repair"] * 2
        assert len(record["orders"]) == 10 and not record["pending"]
        assert gateway.purchase.call_count == 10
    finally:
        restarted.close()


def test_interruption_before_first_claim_keeps_plan_without_marking_paid(store, gateway):
    with patch.object(store, "claim_recipe_order", side_effect=InterruptedError), pytest.raises(InterruptedError):
        interrupted(store, gateway)
    gateway.purchase.assert_not_called()
    record, = store.recipe_history()
    assert len(record["plans"][0]["items"]) == 10
    assert not record["orders"] and not record.get("pending")
    assert not store.order_handled("sell-0")


@pytest.mark.parametrize("changes", [{"buyer_steamid": "other"}, {"sell_order_id": "other"},
                                     {"game": "other"}, {"id": "other"}])
def test_invalid_bill_does_not_poison_pending_row(store, gateway, changes):
    interrupted(store, gateway)
    service = RecipeService(BuyerService(store))
    original = service.last_purchase()
    gateway.request_json.return_value = {"code": "OK", "data": {"items": [{**BILL, **changes}]}}
    with pytest.raises(ValueError, match="匹配"):
        service.recheck_purchase(record_id="batch", order_id="sell-0", bill_id="B123")
    assert service.last_purchase() == original
    assert store.recipe_record("batch")["pending"] == original["pending"]
    assert gateway.purchase.call_count == 1


def test_partial_payment_retains_paid_rows_through_recheck_and_closure(store, gateway):
    interrupted(store, gateway, partial=True)
    service = RecipeService(BuyerService(store))
    with pytest.raises(ValueError, match="已关联"):
        service.recheck_purchase(record_id="batch", order_id="sell-1", bill_id="B123")
    bill = {**BILL, "id": "B456", "sell_order_id": "sell-1", "state": "PAYING"}
    gateway.request_json.return_value = {"code": "OK", "data": {"items": [bill]}}
    result = service.recheck_purchase(record_id="batch", order_id="sell-1", bill_id="B456")
    assert result["uncertain"]["bill_id"] == "B456"
    bill["state"] = "CLOSED"
    result = service.recheck_purchase()
    assert not result["pending"] and result["closed"][0]["bill_id"] == "B456"
    assert [row["bill_id"] for row in result["orders"]] == ["B123"]
    assert len(store.recipe_history()) == 1 and gateway.purchase.call_count == 2


def test_manual_absence_never_retries_or_releases_listing(store, gateway):
    interrupted(store, gateway)
    service = RecipeService(BuyerService(store))
    with pytest.raises(ValueError, match="批次"):
        service.recheck_purchase(record_id="stale", order_id="sell-0", confirmed_absent=True)
    result = service.recheck_purchase(record_id="batch", order_id="sell-0", confirmed_absent=True)
    assert not result["pending"] and not result["orders"]
    assert store.recipe_record("batch")["closed"][0]["confirmed_absent"]
    assert store.order_handled("sell-0") and gateway.purchase.call_count == 1
    gateway.request_json.assert_not_called()


def test_legacy_pending_only_journal_imports_on_startup(store):
    row = {"order_id": "sell-0"}
    store.set_setting(RECIPE_JOURNAL, {"record_id": "batch", "receiver": RECEIVER,
                                      "orders": [], "uncertain": row})
    restarted = Store(store.path)
    try:
        assert restarted.recipe_record("batch")["pending"] == [row]
        assert restarted.get_setting(RECIPE_JOURNAL, {})["pending"] == [row]
    finally:
        restarted.close()


def test_older_batch_can_be_reconciled_without_replacing_latest(store, gateway):
    interrupted(store, gateway)
    latest = {"record_id": "newer", "receiver": RECEIVER, "orders": [{"order_id": "different"}]}
    store.save_recipe_progress(latest)
    service = RecipeService(BuyerService(store))
    service.recheck_purchase(record_id="batch", order_id="sell-0", bill_id="B123")
    assert store.recipe_record("batch")["orders"][0]["bill_id"] == "B123"
    assert service.last_purchase() == latest
    assert gateway.purchase.call_count == 1


def test_process_interrupted_before_response_preserves_claim_and_history(store):
    row = {"order_id": "sell-0"}
    journal = {"record_id": "batch", "receiver": RECEIVER, "orders": [], "pending": [row], "uncertain": row}
    assert store.claim_recipe_order("sell-0", journal)
    assert store.recipe_record("batch")["pending"] == [row]
    assert not store.claim_recipe_order("sell-0", journal)
    assert store.get_setting(RECIPE_JOURNAL, None) == journal
