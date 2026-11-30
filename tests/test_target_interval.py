"""Impossible numeric targets fail before inventory access or sample searches."""

from decimal import Decimal
from threading import Lock
import unittest
from unittest.mock import MagicMock, patch

from src.float_calculator import (
    calculate_output_float, output_interval_is_reachable, parse_wear_ranges,
)
from src.live_special import NoMatchingCombination, search_live, validate_live_target
from src.skin_range_db import SkinRangeDatabase
from src.web_server import WebApplication


class TargetIntervalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.database = SkinRangeDatabase()
        cls.target = cls.database.require_skin("法玛斯 | 复仇")
        cls.ranges = parse_wear_ranges(0, 1, cls.target.minimum, cls.target.maximum)

    def validate(self, wear, precision="0.00000001"):
        return validate_live_target(self.database, target_skin_value=self.target.id,
                                    target_float_value=wear, precision_value=precision)

    def test_both_reported_birthdays_are_rejected_without_sampling(self):
        for wear in ("0.20071103", "0.20061116"):
            with self.subTest(wear=wear), patch("src.live_special._sample_combo") as sample:
                with self.assertRaisesRegex(ValueError, "^目标区间没有可接受的磨损值$"):
                    search_live([], self.database, target_skin_value=self.target.id,
                                target_float_value=wear, precision_value="0.00000001")
                sample.assert_not_called()

    def test_representable_float32_skipped_by_output_mapping_is_rejected(self):
        # This exact float32 exists, but multiplying any normalized average by
        # the FAMAS range skips it. A storage-grid-only check would miss this.
        wear = "0.200611174106597900390625"
        with self.assertRaisesRegex(ValueError, "^目标区间没有可接受的磨损值$"):
            self.validate(wear, "0.000000001")

    def test_wider_interval_and_exact_reachable_lower_bound_are_accepted(self):
        self.validate("0.20061116", "0.00000003")
        self.validate("0.20061118900775909423828125", "0.000000001")

    def test_output_interval_lower_is_inclusive_and_upper_is_exclusive(self):
        output = Decimal.from_float(calculate_output_float([0.3] * 10, self.ranges))
        epsilon = Decimal("0.000000000001")
        self.assertTrue(output_interval_is_reachable(output, output + epsilon, self.ranges))
        self.assertFalse(output_interval_is_reachable(output - epsilon, output, self.ranges))

    def test_valid_outputs_pass_for_offset_and_narrow_skin_ranges(self):
        for low, high in ((0, 1), (0, 0.6), (0.1, 0.6), (0.1, 0.10001)):
            ranges = parse_wear_ranges(0, 1, low, high)
            for values in ([0.0] * 10, [0.3] * 10, [1.0] * 10):
                with self.subTest(bounds=(low, high), values=values[0]):
                    output = Decimal.from_float(calculate_output_float(values, ranges))
                    self.assertTrue(output_interval_is_reachable(
                        output, output + Decimal("1e-12"), ranges))

    def test_empty_and_out_of_output_range_intervals_are_rejected(self):
        for low, high in (("0.2", "0.2"), ("0.7", "0.8"), ("-0.2", "-0.1")):
            with self.subTest(bounds=(low, high)):
                self.assertFalse(output_interval_is_reachable(Decimal(low), Decimal(high), self.ranges))

    def test_inventory_failure_is_not_relabelled_as_a_numeric_interval_failure(self):
        with self.assertRaisesRegex(ValueError, "只有 0 件"):
            search_live([], self.database, target_skin_value=self.target.id,
                        target_float_value="0.20061116", precision_value="0.00000003")

    def test_service_checks_target_before_gc_or_inventory_access(self):
        app = WebApplication.__new__(WebApplication)
        app.database = self.database
        app._gc = MagicMock()
        payload = {"steam_id": "42", "target_skin": self.target.id,
                   "target_float": "0.20061116", "precision": "0.00000001"}
        with self.assertRaisesRegex(ValueError, "^目标区间没有可接受的磨损值$"):
            app.special_live(payload, max_groups=1)
        app._gc.request.assert_not_called()

    def test_live_entry_points_use_the_original_decimal_bounds(self):
        app = WebApplication.__new__(WebApplication)
        app.database = self.database
        app._searches = {}
        app._searches_lock = Lock()
        app._gc_plans = {}
        app._gc_plans_lock = Lock()
        steam_id = "42"
        app.gc_status = MagicMock(return_value={"steam_id": steam_id, "ready": True})
        material = self.database.require_skin("M249 | 冻雨")
        app._gc = MagicMock()
        app._gc.request.return_value = {"steam_id": steam_id, "items": [
            {"id": str(100 + i), "def_index": material.def_index, "paint_index": material.paint_index, "wear": 0.21}
            for i in range(10)
        ]}
        output = Decimal("0.17999999225139617919921875")
        lower = Decimal("0.179999974")
        payload = {"steam_id": steam_id, "search_id": "interval-regression",
                   "target_skin": "MAC-10 | 雪溅", "target_float": str(lower)}
        for calculate in (app.special_live, app.special_one):
            with self.subTest(entry_point=calculate.__name__):
                for precision in ("0.000000017", str(output - lower)):
                    with self.assertRaises(NoMatchingCombination):
                        calculate({**payload, "precision": precision})
                result = calculate({**payload, "precision": str(output - lower + Decimal("1e-27"))})
                self.assertEqual(Decimal.from_float(result["groups"][0]["result_float"]), output)
                result = calculate({**payload, "target_float": str(output), "precision": "1e-27"})
                self.assertEqual(Decimal.from_float(result["groups"][0]["result_float"]), output)

    def test_invalid_input_keeps_specific_parameter_errors(self):
        for wear, precision, error in (("nan", "1e-8", "期望磨损不在"),
                                       ("0.2", "0", "精度必须大于 0"),
                                       ("0.2", "inf", "精度必须大于 0")):
            with self.subTest(wear=wear, precision=precision):
                with self.assertRaisesRegex(ValueError, error):
                    self.validate(wear, precision)


if __name__ == "__main__":
    unittest.main()
