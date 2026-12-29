"""Low-float decimal formatting and database update command hints."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

import pytest

from buff_auto_buy.recipe_market import Goods, Material
from buff_auto_buy.recipe_service import RecipeService
from buff_auto_buy.service import BuffGateway, BuyerService, Listing
from buff_auto_buy.store import Store
from src.float_calculator import float32, format_wear, load_wear_items
from src.live_special import resolve_gc_inventory
from src.skin_range_db import SkinRangeDatabase
from src.tradeup import calculate_contract, resolve_inputs, search_special


@pytest.fixture(scope="module")
def database():
    return SkinRangeDatabase()


@pytest.mark.parametrize(("value", "digits", "expected"), [
    (0.0, 15, "0"),
    (-0.0, 15, "0"),
    (1.0, 15, "1"),
    (0.5, 15, "0.5"),
    (0.2, None, "0.2"),
    (0.2000715434551239, 15, "0.200071543455124"),
    (0.20000715553760529, 17, "0.20000715553760529"),
    (0.0001, 15, "0.0001"),
    (0.00005, 15, "0.00005"),
    (0.00005, None, "0.00005"),
    (1e-7, 15, "0.0000001"),
    (1e-9, 15, "0.000000001"),
])
def test_format_wear_renders_plain_decimals_without_scientific_notation(value, digits, expected):
    rendered = format_wear(value, digits)
    assert rendered == expected
    assert "e" not in rendered.lower()


def test_format_wear_preserves_exact_roundtrip_for_low_float32_values():
    for sample in (0.00005, 0.00001314, 1e-6, 5e-8):
        stored = float32(sample)
        rendered_17 = format_wear(stored, 17)
        rendered_short = format_wear(stored, None)
        for text in (rendered_17, rendered_short):
            assert "e" not in text.lower()
            assert text.startswith("0.0000")
            assert float(text) == stored


def test_contract_and_special_search_format_low_floats_as_plain_decimals(database):
    skin = next(s for s in database.skins if s.can_trade_up and s.minimum == 0.0 and s.maximum == 1.0
                and all(database.require_skin(oid).minimum == 0.0 and database.require_skin(oid).maximum == 1.0
                        for oid in s.outcome_ids))
    inputs = resolve_inputs([{"name": skin.name, "wear": "0.00005"}] * 10, database)
    contract = calculate_contract(inputs, database)
    for outcome in contract["outcomes"]:
        assert "e" not in outcome["wear_text"].lower()
        assert outcome["wear_text"].startswith("0.0000")
    with pytest.raises(ValueError) as exc:
        search_special(inputs, database, target_float_value="0.00001", precision_value="0.0000001",
                       output_min_value="0", output_max_value="1")
    assert "e-" not in str(exc.value).lower()
    assert "0.00001" in str(exc.value)


def test_gc_inventory_and_buff_search_avoid_scientific_notation_on_low_floats(database, monkeypatch):
    material_skin = database.require_skin("新星 | 芯轴")
    resolved = resolve_gc_inventory([
        {"id": str(100 + i), "def_index": material_skin.def_index,
         "paint_index": material_skin.paint_index, "wear": float32(0.00005)}
        for i in range(10)
    ], database)
    assert len(resolved) == 10
    assert all("e" not in row.wear_text.lower() and row.wear_text.startswith("0.0000") for row in resolved)

    with TemporaryDirectory() as directory:
        store = Store(Path(directory) / "low-float.db")
        try:
            service = RecipeService(BuyerService(store))
            gateway = Mock(spec=BuffGateway, _ok=BuffGateway._ok)
            monkeypatch.setattr(service, "_gateway", lambda *args, **kwargs: gateway)
            monkeypatch.setattr(
                "buff_auto_buy.recipe_service.discover_goods",
                lambda _gw, s, _st, *, request=None: [Goods("1", s.name + " (崭新出厂)", s, "普通", 0.0, 0.07, 10)],
            )
            monkeypatch.setattr(
                "buff_auto_buy.recipe_service.read_listings",
                lambda _gw, goods, _lo, _hi, _num, _ids=(): (
                    [Material(goods, Listing(f"{goods.skin.id}-{i}", 10, 0.00005), f"{goods.skin.id}-a{i}", "0.00005")
                     for i in range(10)],
                    False,
                ),
            )
            monkeypatch.setattr("buff_auto_buy.recipe_service.SEARCH_REQUEST_INTERVAL", 0)
            result = service.search(database, "M4A4 | 主机", "0.000049", "0.000002")
            assert result["items"]
            assert "e" not in result["wear"].lower()
            assert result["wear"].startswith("0.0000")
            assert all("e" not in row["wear"].lower() for row in result["outcomes"])
        finally:
            store.close()


def test_missing_database_and_unknown_skin_hints_point_to_current_update_module(database):
    with TemporaryDirectory() as directory:
        missing_db = Path(directory) / "missing.json"
        with pytest.raises(ValueError, match=r"python -m scripts\.update_skin_ranges") as exc:
            SkinRangeDatabase(missing_db)
        assert "update_database.ps1" not in str(exc.value)

        wear_list = Path(directory) / "items.tsv"
        wear_list.write_text("名称\t磨损\n不存在的测试皮肤 | 虚构\t0.15\n", encoding="utf-8")
        with pytest.raises(ValueError, match=r"python -m scripts\.update_skin_ranges") as exc_list:
            load_wear_items(wear_list, database)
        assert "update_database.ps1" not in str(exc_list.value)

    with pytest.raises(ValueError, match=r"python -m scripts\.update_skin_ranges") as exc_req:
        database.require("不存在的测试皮肤 | 虚构")
    assert "update_database.ps1" not in str(exc_req.value)


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is required for frontend module check")
def test_frontend_wear_formatter_handles_low_floats_and_preserves_plain_strings():
    project_root = Path(__file__).resolve().parents[1]
    script = """
import {wear} from "./web/assets/common.js";
const cases = [
  [null, "待同步"],
  [undefined, "待同步"],
  [0, "0"],
  [-0, "0"],
  [1, "1"],
  [0.02, "0.02"],
  [0.2, "0.2"],
  [0.2000715434551239, "0.200071543455124"],
  [0.00005, "0.00005"],
  [5e-7, "0.0000005"],
  [1.23456789e-8, "0.0000000123456789"],
  ["0.13145200", "0.13145200"],
  ["5e-05", "0.00005"],
  ["0.02e+3", "20"],
  ["-0e-8", "0"],
];
const failures = [];
for (const [input, expected] of cases) {
  const actual = wear(input);
  if (actual !== expected) failures.push({input: String(input), expected, actual});
}
process.stdout.write(JSON.stringify(failures));
"""
    completed = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        cwd=project_root, capture_output=True, text=True, check=True, timeout=10,
    )
    assert json.loads(completed.stdout) == []
