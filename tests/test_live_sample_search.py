"""Sample searches cover every ten-item subset and stop on the first match."""

import itertools
import math
import random
import unittest
from dataclasses import replace
from unittest.mock import patch

from src.float_calculator import SearchCancelled, calculate_output_float, parse_wear_ranges
from src.live_special import _sample_combo, search_live
from src.skin_range_db import SkinRangeDatabase
from src.tradeup import resolve_inputs


class LiveSampleSearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.database = SkinRangeDatabase()
        cls.skins = [skin for skin in cls.database.skins if skin.can_trade_up and skin.rarity_rank == 0]
        cls.ranges = parse_wear_ranges(0, 1, 0, 1)

    def sample(self, values, mixed=False):
        entries = []
        for index, value in enumerate(values):
            skin = self.skins[index % len(self.skins)] if mixed else self.skins[0]
            entries.append({"name": skin.name,
                            "wear": repr(skin.minimum + value * (skin.maximum - skin.minimum)),
                            "asset_id": str(1000 + index)})
        return resolve_inputs(entries, self.database)

    def test_no_match_visits_every_subset_once(self):
        sample = self.sample([0.2] * 12)
        target = calculate_output_float((v.item for v in sample[:10]), self.ranges)
        visited = []

        def reject(indices):
            visited.append(indices)
            return False

        indices, _, checked = _sample_combo(sample, target, target + 1e-7, self.ranges, None, reject)
        self.assertIsNone(indices)
        self.assertEqual(checked, 0)
        self.assertEqual(len(visited), math.comb(12, 10))
        self.assertEqual(set(visited), set(itertools.combinations(range(12), 10)))

    def test_all_eleven_left_right_allocations_are_searched(self):
        sample = self.sample([0.2] * 20)
        target = calculate_output_float((v.item for v in sample[:10]), self.ranges)
        allocations = set()
        visited = 0

        def reject(indices):
            nonlocal visited
            visited += 1
            allocations.add(sum(index < 10 for index in indices))
            return False

        self.assertIsNone(_sample_combo(sample, target, target + 1e-7, self.ranges, None, reject)[0])
        self.assertEqual(allocations, set(range(11)))
        self.assertEqual(visited, math.comb(20, 10))

    def test_forty_item_sample_finds_match_entirely_in_either_half(self):
        for start in (0, 20):
            with self.subTest(start=start):
                values = [0.9] * 40
                values[start:start + 10] = [0.1] * 10
                sample = self.sample(values)
                wanted = tuple(range(start, start + 10))
                target = calculate_output_float((sample[i].item for i in wanted), self.ranges)
                indices, result, _ = _sample_combo(sample, target, target + 1e-7, self.ranges, None)
                self.assertEqual(indices, wanted)
                self.assertEqual(result, target)

    def test_first_valid_match_returns_without_scanning_more_candidates(self):
        sample = self.sample([0.2] * 40)
        target = calculate_output_float((v.item for v in sample[:10]), self.ranges)
        visited = []

        def accept(indices):
            visited.append(indices)
            return True

        indices, result, checked = _sample_combo(sample, target, target + 1e-7, self.ranges, None, accept)
        self.assertEqual(visited, [indices])
        self.assertEqual(checked, 1)
        self.assertEqual(result, target)

    def test_matches_brute_force_with_float32_rounding_and_mixed_ranges(self):
        rng = random.Random(713)
        sample = self.sample([rng.uniform(0.05, 0.95) for _ in range(14)], mixed=True)
        combinations = list(itertools.combinations(range(14), 10))
        for lower, upper in ((0, 1), (0, 0.6), (0.1, 0.6), (0.1, 0.10001)):
            ranges = parse_wear_ranges(0, 1, lower, upper)
            outputs = {indices: calculate_output_float((sample[i].item for i in indices), ranges)
                       for indices in combinations}
            for target in (outputs[combinations[0]], outputs[combinations[-1]], ranges.output_max):
                with self.subTest(bounds=(lower, upper), target=target):
                    precision = 1e-8
                    valid = {indices for indices, output in outputs.items()
                             if target <= output < target + precision}
                    indices, result, _ = _sample_combo(sample, target, target + precision, ranges, None)
                    self.assertEqual(indices is not None, bool(valid))
                    if indices is not None:
                        self.assertIn(indices, valid)
                        self.assertEqual(result, outputs[indices])

    def test_cancel_during_subset_table_build(self):
        sample = self.sample([0.2] * 40)
        checks = 0

        def stop():
            nonlocal checks
            checks += 1
            return checks == 4

        with self.assertRaises(SearchCancelled):
            _sample_combo(sample, 0.2, 0.200001, self.ranges, stop)
        self.assertEqual(checks, 4)

    def test_cancel_during_candidate_scan(self):
        sample = self.sample([0.2] * 20)
        visited = []

        def reject(indices):
            visited.append(indices)
            return False

        with self.assertRaises(SearchCancelled):
            _sample_combo(sample, 0.2, 0.200001, self.ranges, lambda: bool(visited), reject)
        self.assertGreater(len(visited), 0)
        self.assertLessEqual(len(visited), 64)

    def test_shortage_counts_only_compatible_materials_before_sampling(self):
        sample = self.sample([0.2] * 12)
        target = sample[0].skin.outcome_ids[0]
        for normal, tracked in ((0, 0), (0, 9), (6, 6), (9, 3)):
            items = sample[:normal] + [replace(v, variant="StatTrak™") for v in sample[normal:normal + tracked]]
            with self.subTest(normal=normal, tracked=tracked), patch("src.live_special._sample_combo") as search:
                with self.assertRaises(ValueError) as error:
                    search_live(items, self.database, target_skin_value=target,
                                target_float_value="0.2", precision_value="0.000001")
                search.assert_not_called()
                self.assertIn(f"普通（含纪念品）{normal} 件，还缺 {10 - normal} 件", str(error.exception))
                self.assertIn(f"StatTrak™ {tracked} 件，还缺 {10 - tracked} 件", str(error.exception))
                self.assertNotIn("抽样", str(error.exception))

    def test_souvenirs_count_toward_normal_group_but_not_stattrak(self):
        sample = self.sample([0.2] * 11)
        sample[0] = replace(sample[0], variant="纪念品")
        sample[-1] = replace(sample[-1], variant="StatTrak™")
        with patch("src.live_special._sample_combo", return_value=(None, 0.0, 1)) as search:
            with self.assertRaisesRegex(ValueError, "抽样未找到"):
                search_live(sample, self.database, target_skin_value=sample[0].skin.outcome_ids[0],
                            target_float_value="0.2", precision_value="0.000001")
            self.assertEqual(search.call_count, 5)
            self.assertCountEqual(search.call_args.args[0], sample[:10])

    def test_retries_only_after_a_sample_finishes_and_stops_after_five(self):
        sample = self.sample([0.2] * 40)
        target = self.database.skin(sample[0].skin.outcome_ids[0])
        with patch("src.live_special._sample_combo", return_value=(None, 0.0, 7)) as search:
            with self.assertRaisesRegex(ValueError, "未找到目标组合"):
                search_live(sample, self.database, target_skin_value=target.id,
                            target_float_value="0.2", precision_value="0.000001", max_groups=1)
        self.assertEqual(search.call_count, 5)
        self.assertTrue(all(len(call.args[0]) == 20 for call in search.call_args_list))

    def test_live_search_stops_sampling_as_soon_as_a_match_is_found(self):
        sample = self.sample([0.2] * 40)
        target = self.database.skin(sample[0].skin.outcome_ids[0])
        with patch("src.live_special._sample_combo", side_effect=[(None, 0.0, 7),
                                                                 (tuple(range(10)), 0.2, 1)]) as search:
            result = search_live(sample, self.database, target_skin_value=target.id,
                                 target_float_value="0.2", precision_value="0.000001", max_groups=1)
        self.assertEqual(search.call_count, 2)
        self.assertEqual(result["groups"][0]["attempts"], 2)
        self.assertEqual(result["candidates_checked"], 8)


if __name__ == "__main__":
    unittest.main()
