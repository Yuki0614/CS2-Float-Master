"""Regression coverage for StatTrak target selection through GC and BUFF."""

from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from unittest.mock import Mock
from urllib.parse import parse_qs, urlparse

import pytest

from buff_auto_buy.recipe_service import RecipeService, search_recipe_targets
from buff_auto_buy.service import BuffGateway, BuyerService
from buff_auto_buy.store import Store
from src.skin_range_db import SkinRangeDatabase
from src.tradeup import calculate_contract, resolve_inputs
from src.web_server import WebApplication


@pytest.fixture(scope="module")
def database():
    return SkinRangeDatabase()


@pytest.mark.parametrize("query", [
    "计数器 AK47 红线", "暗金AK-47红线", "st 红线", "红线计数器", "StatTrak™ 红线",
    "AK-47（StatTrak™） | 红线 (久经沙场)", "AK-47 (StatTrak) | 红线（略有磨损）",
])
def test_search_recognizes_counter_labels(database, query):
    target = "StatTrak™ AK-47 | 红线"
    buff = search_recipe_targets(database, query)
    assert target in buff and all(name.startswith("StatTrak™ ") for name in buff)
    for outputs in (True, False):
        matches = database.contract_suggestions(query, outputs=outputs, limit=12)
        assert target in [item["name"] for item in matches]
        assert all(item["variant"] == "StatTrak™" for item in matches)


def test_supported_variants_only(database):
    assert search_recipe_targets(database, "AK-47 | 红线") == ["AK-47 | 红线", "StatTrak™ AK-47 | 红线"]
    assert search_recipe_targets(database, "主机") == ["M4A4 | 主机"]
    assert search_recipe_targets(database, "计数器 主机") == []
    assert search_recipe_targets(database, "纪念品 主机") == []
    assert database.contract_suggestions("纪念品 芯轴", outputs=False, limit=12)[0]["name"] == "纪念品 新星 | 芯轴"


def test_pasted_materials_keep_variant(database):
    rows = [{"name": "MAC-10(StatTrak™) | 炽热 (久经沙场)", "wear": "0.2"}] * 10
    result = calculate_contract(resolve_inputs(rows, database), database)
    assert result["variant"] == "StatTrak™"
    assert all(row["skin"]["name"].startswith("StatTrak™ ") for row in result["outcomes"])
    rows[0] = {"name": "MAC-10 | 炽热", "wear": "0.2"}
    with pytest.raises(ValueError, match="不能与普通"):
        calculate_contract(resolve_inputs(rows, database), database)


@pytest.mark.parametrize("variant,tracked", [("StatTrak™", True), ("普通", False)])
def test_selected_variant_survives_inventory_and_gc_plan(database, variant, tracked):
    app = WebApplication.__new__(WebApplication)
    app.database = database
    app._gc = Mock()
    app._gc_plans = {}
    app._gc_plans_lock = Lock()
    target = next(row for row in database.contract_suggestions("AK-47 红线", outputs=True, limit=12)
                  if row["variant"] == variant)
    inventory = [{"id": str(100 + i), "def_index": 17, "paint_index": 284, "wear": 0.2,
                  "stattrak": i >= 10} for i in range(20)]
    payload = {"steam_id": "123", "target_skin": target["id"], "target_variant": target["variant"],
               "target_float": "0.21999", "precision": "0.00002"}
    status = {"ready": True, "steam_id": "123"}
    app._gc.request.side_effect = [status, {"items": inventory}, status, {"items": inventory[1:19]}]
    result = app.special_live(payload, max_groups=1)
    assert result["target_skin"]["name"] == target["name"]
    assert result["included_count"] == 10
    group = result["groups"][0]
    assert {item["variant"] for item in group["items"]} == {variant}
    plan = app._gc_plan(group["gc_plan_token"])
    assert plan["recipe"] == (13 if tracked else 3)
    with pytest.raises(ValueError, match="还缺 1 件"):
        app.special_live(payload, max_groups=1)


@pytest.fixture
def store():
    with TemporaryDirectory() as folder:
        store = Store(Path(folder) / "recipes.db")
        try:
            yield store
        finally:
            store.close()


def test_buff_catalog_and_listings_keep_versions_separate(database, store, monkeypatch):
    service = RecipeService(BuyerService(store))
    requested = set()

    def request(url, **kwargs):
        params = parse_qs(urlparse(url).query)
        if "search" in params:
            items = [
                {"id": 1, "name": "MAC-10 | 炽热 (久经沙场)", "market_hash_name": "MAC-10 | Heat (Field-Tested)"},
                {"id": 2, "name": "MAC-10 (StatTrak™) | 炽热 (久经沙场)",
                 "market_hash_name": "StatTrak™ MAC-10 | Heat (Field-Tested)"},
                {"id": 3, "name": "MAC-10（计数器） | 炽热 (久经沙场)",
                 "market_hash_name": "MAC-10 | Heat (Field-Tested)"},
            ]
        else:
            goods = params["goods_id"][0]
            requested.add(goods)
            items = [{"id": str(100 + i), "goods_id": goods, "mode": 5, "price": "1.00",
                      "asset_info": {"assetid": str(200 + i), "paintwear": "0.2"}} for i in range(10)]
        return {"code": "OK", "data": {"items": items}}

    gateway = Mock(request_json=request, _ok=BuffGateway._ok)
    monkeypatch.setattr(service, "_gateway", lambda *args, **kwargs: gateway)
    for name, expected_id in [("AK-47（StatTrak™） | 红线", "2"), ("AK-47 | 红线", "1")]:
        requested.clear()
        result = service.search(database, name, "0.21999", "0.00002")
        assert requested == {expected_id}
        assert len(result["items"]) == 10
        assert {item["goods_id"] for item in result["items"]} == {expected_id}
        assert result["target"].startswith("StatTrak™ ") == (expected_id == "2")
        assert all(row["name"].startswith("StatTrak™ ") == (expected_id == "2") for row in result["outcomes"])
