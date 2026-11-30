"""Purchased materials become durable records and are never blindly replaced in GC."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from unittest.mock import MagicMock

import pytest

from buff_auto_buy.store import Store
from src.buff_recipe_history import RecipeHistory, match_purchased_materials
from src.float_calculator import float32
from src.skin_range_db import SkinRangeDatabase
from src.web_server import WebApplication

RECEIVER = "76561198000000001"


@pytest.fixture
def bought():
    database = SkinRangeDatabase()
    skin = database.require_skin("新星 | 芯轴")
    orders, inventory = [], []
    for i in range(10):
        original_id = str(1000 + i)
        wear = float32(0.2 + i / 10000)
        orders.append({"name": skin.name, "skin_id": skin.id, "variant": "普通", "wear": str(wear),
                       "paint_seed": i, "price_cents": 3, "asset_id": original_id,
                       "bill_id": f"bill-{i}", "order_id": f"order-{i}"})
        inventory.append({"id": str(2000 + i), "original_id": original_id if i < 5 else "",
                          "def_index": skin.def_index, "paint_index": skin.paint_index, "paint_seed": i,
                          "wear": wear, "quality": 4, "stattrak": False})
    inventory[5].update(casket_id="999", casket_name="材料箱")
    return database, orders, inventory


@pytest.fixture
def store():
    with TemporaryDirectory() as directory:
        value = Store(Path(directory) / "recipe-history.db")
        try:
            yield value
        finally:
            value.close()


def put_purchase(store, orders):
    journal = {"record_id": "purchase", "created_at": store.now(), "name": "M4A4 | 主机",
               "target_wear": "0.2", "precision": "1e-8", "receiver": RECEIVER, "orders": orders, "uncertain": None}
    store.finish_recipe_orders([row["order_id"] for row in orders], journal)
    return journal


def test_history_excludes_unpaid_and_updates_same_group_when_completed(bought, store):
    _, orders, _ = bought
    put_purchase(store, [])
    assert store.recipe_history() == []
    put_purchase(store, orders[:4])
    assert len(store.recipe_record("purchase")["orders"]) == 4
    put_purchase(store, orders)
    assert len(store.recipe_history()) == 1 and len(store.recipe_record("purchase")["orders"]) == 10
    store.record_order(orders[0]["order_id"], "recipe_buyer_offer")
    store.delete_recipe_record("purchase")
    put_purchase(store, orders)
    assert store.recipe_history() == []
    assert store.order_handled(orders[0]["order_id"])


def test_exact_inventory_match_handles_new_asset_ids_and_components(bought):
    database, orders, inventory = bought
    plan = match_purchased_materials(database, orders, inventory)
    assert [row["asset_id"] for row in plan] == [row["id"] for row in inventory]
    assert plan[5]["casket_id"] == "999"
    nearby = {**inventory[5], "id": "3000", "wear": float32(inventory[5]["wear"] + 3e-8)}
    with pytest.raises(ValueError, match="尚未到账或库存中已找不到"):
        match_purchased_materials(database, orders, inventory[:5] + [nearby] + inventory[6:])
    with pytest.raises(ValueError, match="多件同磨损"):
        match_purchased_materials(database, orders, inventory + [{**inventory[5], "id": "3000"}])
    with pytest.raises(ValueError, match="交易保护期"):
        match_purchased_materials(database, orders, [dict(inventory[0], trade_protected=True), *inventory[1:]])


@pytest.mark.parametrize('fails', [False, True])
def test_record_switches_receiver_confirms_then_submits_once(bought, store, fails):
    database, orders, inventory = bought
    put_purchase(store, orders)
    app = WebApplication.__new__(WebApplication)
    app.database = database
    app.buyer = MagicMock(store=store)
    app._gc_plans = {}
    app._gc_plans_lock = Lock()
    app._gc = MagicMock()
    saved = [{"steam_id": RECEIVER, "label": "Receiver", "key": "receiver"}]
    switched = {"steam_id": RECEIVER, "accounts": saved, "active_key": "receiver", "ready": True, "phase": "ready"}
    app.gc_status = MagicMock(side_effect=[{**switched, "active_key": "other", "steam_id": "11111111111111111"}, switched])
    app.gc_switch = MagicMock(return_value=switched)
    history = RecipeHistory(app)

    def bridge_request(path, payload):
        assert payload["expected_steam_id"] == RECEIVER
        if path == "/inventory-diagnosis":
            return {"steam_id": RECEIVER, "items": inventory}
        assert payload["items"][5]["asset_id"] == "2005"
        assert payload["items"][5]["casket_id"] == "999"
        if path == "/verify":
            assert store.recipe_record("purchase")["craft_state"] == "ready"
            return {"steam_id": RECEIVER}
        assert path == "/execute"
        assert store.recipe_record("purchase")["craft_state"] == "submitted"
        if fails:
            raise ValueError("GC 响应超时，结果未知")
        return {"gained_item_ids": ["3000"], "gained_items": []}

    app._gc.request.side_effect = bridge_request
    review = history.prepare("purchase")
    app.gc_switch.assert_called_once_with({"key": "receiver"})
    assert [call.args[0] for call in app._gc.request.call_args_list] == ["/inventory-diagnosis"]
    if fails:
        with pytest.raises(ValueError, match="结果未知"):
            history.execute(review["token"])
        assert store.recipe_record("purchase")["craft_state"] == "uncertain"
    else:
        assert history.execute(review["token"])["gained_item_ids"] == ["3000"]
        assert store.recipe_record("purchase")["craft_state"] == "completed"
    with pytest.raises(ValueError, match="已失效"):
        history.execute(review["token"])
    with pytest.raises(ValueError, match="已经提交过"):
        history.prepare("purchase")
    assert [call.args[0] for call in app._gc.request.call_args_list] == ["/inventory-diagnosis", "/verify", "/execute"]
