"""Inventory component provenance survives calculation, confirmation and execution."""

import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.skin_range_db import SkinRangeDatabase
from src.web_server import WebApplication
from src.float_calculator import calculate_output_float, parse_wear_ranges
from src.tradeup import resolve_inputs


class StorageCalculationTests(unittest.TestCase):
    def setUp(self):
        self.database = SkinRangeDatabase()
        self.skin = next(skin for skin in self.database.skins if skin.can_trade_up
                         and skin.rarity_rank in range(4) and skin.def_index is not None
                         and skin.paint_index is not None and skin.outcome_ids)
        self.target = self.database.skin(self.skin.outcome_ids[0])
        self.wear = self.skin.minimum + (self.skin.maximum - self.skin.minimum) * 0.2
        self.account = "76561198000000001"
        self.app = WebApplication.__new__(WebApplication)
        self.app.database = self.database
        self.app._gc = MagicMock()
        self.app._gc_plans = {}
        self.app._gc_plans_lock = threading.Lock()
        self.items = [{"name": self.skin.name, "wear": str(self.wear), "asset_id": str(1000 + i),
                       "variant": "普通", "casket_id": "900" if i < 3 else ""} for i in range(10)]

    def test_live_search_uses_component_items_and_preserves_sources_in_plan(self):
        resolved = resolve_inputs(self.items, self.database)
        ranges = parse_wear_ranges(0, 1, self.target.minimum, self.target.maximum)
        output = calculate_output_float((item.item for item in resolved), ranges)
        snapshot = {"account_name": "Test", "storage_unit_count": 1, "stored_item_count": 3,
                    "items": [{"id": item["asset_id"], "def_index": self.skin.def_index,
                               "paint_index": self.skin.paint_index, "wear": self.wear,
                               "quality": 4, "stattrak": False, "casket_id": item["casket_id"],
                               "casket_name": "材料箱" if item["casket_id"] else ""} for item in self.items]}
        self.app._gc.request.side_effect = [{"ready": True, "steam_id": self.account}, snapshot]
        result = self.app.special_live({"steam_id": self.account, "target_skin": self.target.id,
                                       "target_float": repr(output), "precision": "0.000001"}, max_groups=1)
        group = result["groups"][0]
        self.assertEqual(group["stored_item_count"], 3)
        self.assertEqual(result["storage_unit_count"], 1)
        self.assertTrue(all(item["casket_name"] == "材料箱" for item in group["items"] if item["casket_id"]))
        plan = self.app._gc_plan(group["gc_plan_token"])
        self.assertEqual(plan["expected_steam_id"], self.account)
        self.assertEqual(sum(bool(item["casket_id"]) for item in plan["items"]), 3)

    def test_execute_preserves_component_ids_and_binds_account_and_consumes_plan(self):
        prepared = self.app.prepare_gc({"items": self.items, "expected_steam_id": self.account})
        ids = [item["asset_id"] for item in self.items]
        self.app._gc.request.side_effect = [{"steam_id": self.account, "matched_item_ids": ids},
                                          {"gained_item_ids": ["5000"]}]
        self.app.gc_execute(prepared["token"], self.account, ids)
        for call in self.app._gc.request.call_args_list:
            self.assertEqual([item["casket_id"] for item in call.args[1]["items"]],
                             [item["casket_id"] for item in self.items])
            self.assertEqual(call.args[1]["expected_steam_id"], self.account)
        with self.assertRaisesRegex(ValueError, "失效"):
            self.app.gc_execute(prepared["token"], self.account, ids)

    def test_wrong_account_or_invalid_component_id_cannot_execute(self):
        prepared = self.app.prepare_gc({"items": self.items, "expected_steam_id": self.account})
        with self.assertRaisesRegex(ValueError, "账号与计算时不一致"):
            self.app.gc_execute(prepared["token"], "76561198000000002")
        self.app._gc.request.assert_not_called()
        invalid = [{**item} for item in self.items]
        invalid[0]["asset_id"] = ""
        with self.assertRaisesRegex(ValueError, "组件 ID 和物品 ID"):
            self.app.prepare_gc({"items": invalid})


if __name__ == "__main__":
    unittest.main()
