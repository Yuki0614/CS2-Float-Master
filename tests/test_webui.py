import unittest
from unittest.mock import patch

from src.float_calculator import (
    Combo,
    SearchOutcome,
    calculate_output_float,
    parse_wear_ranges,
)
from src.skin_range_db import SkinRangeDatabase
from src.tradeup import (
    calculate_contract,
    exclude_inventory_entries,
    resolve_inputs,
    search_special,
)
from src.web_server import WebApplication


class WebUiLogicTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.database = SkinRangeDatabase()
        cls.input_skin = next(
            skin
            for skin in cls.database.skins
            if skin.can_trade_up and skin.outcome_ids and skin.rarity_rank is not None
        )
        cls.target_skin = cls.database.require_skin(cls.input_skin.outcome_ids[0])
        cls.wear = (cls.input_skin.minimum + cls.input_skin.maximum) / 2
        cls.entries = [
            {"name": cls.input_skin.name, "wear": format(cls.wear, ".12g")}
            for _ in range(10)
        ]

    def test_generated_database_has_catalog_and_relationships(self):
        self.assertTrue(self.database.has_catalog)
        self.assertGreater(len(self.database.collections), 40)
        self.assertGreater(len(self.database.cases), 20)
        self.assertIn(self.target_skin.id, self.input_skin.outcome_ids)
        self.assertEqual(self.target_skin.rarity_rank, self.input_skin.rarity_rank + 1)

    def test_exact_contract_probabilities_and_wears(self):
        inputs = resolve_inputs(self.entries, self.database)
        result = calculate_contract(inputs, self.database)
        self.assertAlmostEqual(result["probability_total"], 1.0)
        self.assertTrue(result["outcomes"])
        for outcome in result["outcomes"]:
            skin = outcome["skin"]
            self.assertGreaterEqual(outcome["wear"], skin["min"])
            self.assertLessEqual(outcome["wear"], skin["max"])

    def test_contract_rejects_mixed_rarity(self):
        other = next(
            skin
            for skin in self.database.skins
            if skin.can_trade_up and skin.rarity_rank != self.input_skin.rarity_rank
        )
        entries = list(self.entries)
        entries[-1] = {
            "name": other.name,
            "wear": format((other.minimum + other.maximum) / 2, ".12g"),
        }
        with self.assertRaisesRegex(ValueError, "同一品质"):
            calculate_contract(resolve_inputs(entries, self.database), self.database)

    def test_souvenir_can_mix_with_normal_and_outputs_normal(self):
        entries = list(self.entries)
        entries[0] = {
            "name": f"纪念品 {self.input_skin.name}",
            "wear": entries[0]["wear"],
        }
        result = calculate_contract(resolve_inputs(entries, self.database), self.database)
        self.assertEqual(result["variant"], "普通（纪念品属性移除）")

    def test_stattrak_cannot_mix_with_normal(self):
        entries = list(self.entries)
        entries[0] = {
            "name": f"StatTrak™ {self.input_skin.name}",
            "wear": entries[0]["wear"],
        }
        with self.assertRaisesRegex(ValueError, "StatTrak"):
            calculate_contract(resolve_inputs(entries, self.database), self.database)

    def test_special_inventory_name_exclusion_matches_legacy_logic(self):
        entries = [
            {"name": "P90 | 灰色烟幕", "wear": "0.1"},
            {"name": "SCAR-20 | 锌元素", "wear": "0.2"},
            {"name": "P250 | 绛络", "wear": "0.3"},
        ]
        kept, excluded = exclude_inventory_entries(entries, ("p90", "锌元素"))
        self.assertEqual([entry["name"] for entry in kept], ["P250 | 绛络"])
        self.assertEqual(len(excluded), 2)

    def test_special_search_uses_real_target_relationship(self):
        inputs = resolve_inputs(self.entries, self.database)
        ranges = parse_wear_ranges(0, 1, self.target_skin.minimum, self.target_skin.maximum)
        expected = calculate_output_float([value.item for value in inputs], ranges)
        result = search_special(
            inputs,
            self.database,
            target_float_value=repr(expected - 1e-8),
            precision_value="0.000001",
            target_skin_value=self.target_skin.name,
        )
        self.assertEqual(result["group_count"], 1)
        self.assertEqual(len(result["groups"][0]["items"]), 10)
        self.assertEqual(result["target_skin"]["id"], self.target_skin.id)

    def test_special_search_removes_each_match_before_continuing(self):
        inputs = resolve_inputs(self.entries * 2, self.database)
        ranges = parse_wear_ranges(0, 1, self.target_skin.minimum, self.target_skin.maximum)
        expected = calculate_output_float([value.item for value in inputs[:10]], ranges)
        result = search_special(
            inputs,
            self.database,
            target_float_value=repr(expected - 1e-8),
            precision_value="0.000001",
            target_skin_value=self.target_skin.name,
        )
        self.assertEqual(result["group_count"], 2)
        self.assertEqual(result["position_scheme"], "remaining_inventory")
        self.assertEqual(result["remaining_count"], 0)
        self.assertEqual(
            [item["position"] for item in result["groups"][0]["items"]],
            list(range(1, 11)),
        )
        self.assertEqual(
            [item["position"] for item in result["groups"][1]["items"]],
            list(range(1, 11)),
        )
        self.assertEqual(
            [item["original_position"] for item in result["groups"][1]["items"]],
            list(range(11, 21)),
        )

    def test_special_search_grows_window_and_resets_after_each_match(self):
        inputs = resolve_inputs(self.entries * 5, self.database)
        searched_window_sizes = []
        matched_groups = 0

        def fake_find_combo(items, **kwargs):
            nonlocal matched_groups
            searched_window_sizes.append(len(items))
            should_match = (
                (matched_groups == 0 and len(items) == 40)
                or (matched_groups == 1 and len(items) == 30)
            )
            if should_match:
                matched_groups += 1
                combo = Combo(tuple(range(10)), kwargs["target"], 0.0)
                return SearchOutcome(combo, combo, 1, 0.01)
            return SearchOutcome(None, None, 1, 0.01)

        with patch("src.tradeup.find_combo", side_effect=fake_find_combo):
            result = search_special(
                inputs,
                self.database,
                target_float_value=repr(self.target_skin.minimum),
                precision_value="0.000001",
                target_skin_value=self.target_skin.name,
            )

        self.assertEqual(searched_window_sizes, [30, 35, 40, 30, 30])
        self.assertEqual(
            [group["window_used"] for group in result["groups"]],
            [40, 30],
        )

    def test_special_search_stops_at_fifty_items(self):
        inputs = resolve_inputs(self.entries * 6, self.database)
        searched_window_sizes = []

        def no_match(items, **_kwargs):
            searched_window_sizes.append(len(items))
            return SearchOutcome(None, None, 1, 0.01)

        with patch("src.tradeup.find_combo", side_effect=no_match):
            with self.assertRaisesRegex(ValueError, "没有找到"):
                search_special(
                    inputs,
                    self.database,
                    target_float_value=repr(self.target_skin.minimum),
                    precision_value="0.000001",
                    target_skin_value=self.target_skin.name,
                )

        self.assertEqual(searched_window_sizes, [30, 35, 40, 45, 50])

    def test_web_application_catalog_endpoints(self):
        app = WebApplication(self.database)
        meta = app.meta()
        self.assertGreater(meta["skin_count"], 1000)
        groups = app.catalog_groups("collections", "")
        self.assertTrue(groups["items"])
        detail = app.catalog_group("collections", groups["items"][0]["id"])
        self.assertTrue(detail["skins"])


if __name__ == "__main__":
    unittest.main()
