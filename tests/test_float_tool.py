import unittest
from decimal import Decimal
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from src.float_calculator import (
    Combo,
    SearchOutcome,
    WearRanges,
    calculate_file,
    calculate_float32_average,
    calculate_output_float,
    find_combo,
    float32,
    float32_ceiling,
    load_wear_items,
    parse_wear_ranges,
    prompt_calculation_parameters,
    synthesize_groups,
    wear_items_from_tokens,
)
from src.skin_range_db import SkinRangeDatabase, normalize_skin_name
from src.wear_extractor import (
    extract_file,
    extract_files,
    extract_wears,
    inspect_files,
    main as extractor_main,
)
from src.wear_list_io import parse_wear_list


class FloatToolTests(unittest.TestCase):
    def test_rejects_old_labeled_wear_text(self):
        text = "价格 0.12\n磨损: 0.07394742965698242\n略有磨损198\n磨损：0.5"
        with self.assertRaisesRegex(ValueError, "第一行必须是"):
            extract_wears(text)

    def test_extracts_name_and_wear_table(self):
        text = "\n".join(
            (
                "名称\t磨损",
                "沙漠之鹰 | 薄荷折扇 (略有磨损)\t0.1014862135052681",
                "P90 | 珊瑚挽歌 (略有磨损)\t0.0884895995259285",
                "P2000 | 皇家巴洛克 (略有磨损)\t0.08858024328947067",
            )
        )
        self.assertEqual(
            extract_wears(text),
            [
                "0.1014862135052681",
                "0.0884895995259285",
                "0.08858024328947067",
            ],
        )

    def test_inventory_preview_lists_total_types_names_and_counts(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / "source.tsv"
            source.write_text(
                "\n".join(
                    (
                        "名称\t磨损",
                        "P90 | 珊瑚挽歌 (略有磨损)\t0.1",
                        "沙漠之鹰 | 薄荷折扇 (略有磨损)\t0.2",
                        "P90 | 珊瑚挽歌 (略有磨损)\t0.3",
                    )
                ),
                encoding="utf-8",
            )

            summary = inspect_files((source,))

            self.assertEqual(summary.count, 3)
            self.assertEqual(summary.skin_type_count, 2)
            self.assertEqual(
                summary.skin_counts,
                (
                    ("P90 | 珊瑚挽歌 (略有磨损)", 2),
                    ("沙漠之鹰 | 薄荷折扇 (略有磨损)", 1),
                ),
            )
            with patch("sys.stdout", new_callable=StringIO) as output:
                exit_code = extractor_main(["--inspect-only", str(source)])
            self.assertEqual(exit_code, 0)
            self.assertIn("皮肤总数: 3", output.getvalue())
            self.assertIn("皮肤种类: 2", output.getvalue())
            self.assertIn("磨损区间 0～0.6", output.getvalue())

    def test_chinese_skin_database_ignores_exterior_suffix(self):
        database = SkinRangeDatabase()
        skin_range = database.require("P90 | 珊瑚挽歌 (略有磨损)")
        self.assertEqual((skin_range.minimum, skin_range.maximum), (0.0, 0.6))
        self.assertEqual(
            normalize_skin_name("StatTrak™ P90 | 珊瑚挽歌（久经沙场）"),
            "P90 | 珊瑚挽歌",
        )

    def test_galil_ar_buff_name_matches_database_alias(self):
        database = SkinRangeDatabase()
        skin_range = database.require("加利尔 AR | 灰色烟幕 (略有磨损)")
        self.assertEqual((skin_range.minimum, skin_range.maximum), (0.0, 0.6))
        self.assertEqual(
            normalize_skin_name("加利尔 AR | 灰色烟幕 (略有磨损)"),
            "加利尔AR | 灰色烟幕",
        )

    def test_glock_18_buff_name_matches_database_alias(self):
        database = SkinRangeDatabase()
        buff_name = "格洛克 18 型 | 格更鸟 (略有磨损)"

        skin_range = database.require(buff_name)
        skin = database.require_skin(buff_name)

        self.assertEqual((skin_range.minimum, skin_range.maximum), (0.0, 0.67))
        self.assertEqual(skin.name, "格洛克18型 | 格更鸟")
        self.assertEqual(
            normalize_skin_name(buff_name),
            "格洛克18型 | 格更鸟",
        )

    def test_named_work_list_loads_each_skins_own_range(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "remaining.tsv"
            path.write_text(
                "\n".join(
                    (
                        "名称\t磨损",
                        "P90 | 珊瑚挽歌 (略有磨损)\t0.06",
                        "沙漠之鹰 | 都市 DDPAT (略有磨损)\t0.134",
                    )
                )
                + "\n",
                encoding="utf-8",
            )

            items = load_wear_items(path)

            self.assertEqual(
                (items[0].input_min, items[0].input_max),
                (float32(0.0), float32(0.6)),
            )
            self.assertEqual(
                (items[1].input_min, items[1].input_max),
                (float32(0.06), float32(0.8)),
            )
            result = calculate_output_float(
                items,
                parse_wear_ranges("0", "1", "0", "1"),
            )
            total = float32(0.0)
            for item in items:
                width = float32(item.input_max - item.input_min)
                normalized = float32(
                    float32(item.value - item.input_min) / width
                )
                total = float32(total + normalized)
            expected = float32(total / float32(2))
            self.assertEqual(result, expected)

            combo_items = items * 5
            combo_target = calculate_output_float(
                combo_items,
                parse_wear_ranges("0", "1", "0", "0.75"),
            )
            outcome = find_combo(
                combo_items,
                combo_target,
                1e-6,
                upper_bound=combo_target + 1e-6,
                wear_ranges=parse_wear_ranges("0", "1", "0", "0.75"),
            )
            self.assertIsNotNone(outcome.match)
            self.assertEqual(outcome.match.result_float, combo_target)

    def test_calculation_prompt_only_asks_target_precision_and_output_range(self):
        with patch(
            "builtins.input",
            side_effect=("0.1", "0.0001", "0", "0.75"),
        ) as mocked_input:
            values = prompt_calculation_parameters()

        self.assertEqual(values, ("0.1", "0.0001", "0", "0.75"))
        self.assertEqual(mocked_input.call_count, 4)

    def test_name_keywords_remove_all_matching_items(self):
        text = "\n".join(
            (
                "名称\t磨损",
                "P90 | 珊瑚挽歌 (略有磨损)\t0.1",
                "P90 | 珊瑚挽歌 (略有磨损)\t0.1",
                "沙漠之鹰 | 薄荷折扇 (略有磨损)\t0.2",
                "P2000 | 皇家巴洛克 (略有磨损)\t0.3",
            )
        )
        self.assertEqual(
            extract_wears(
                text,
                excluded_name_keywords=("珊瑚", "p2000"),
            ),
            ["0.2"],
        )

    def test_name_filter_removes_items_from_saved_lists_and_positions(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.tsv"
            original = root / "original.txt"
            remaining = root / "remaining.txt"
            source.write_text(
                "\n".join(
                    (
                        "名称\t磨损",
                        "P90 | 珊瑚挽歌 (略有磨损)\t0.1",
                        "沙漠之鹰 | 薄荷折扇 (略有磨损)\t0.2",
                        "P2000 | 皇家巴洛克 (略有磨损)\t0.3",
                    )
                ),
                encoding="utf-8",
            )

            summary = extract_file(
                source,
                original,
                remaining,
                excluded_name_keywords=("珊瑚", "P2000"),
            )

            self.assertEqual(summary.tokens, ("0.2",))
            self.assertEqual(summary.excluded_tokens, ("0.1", "0.3"))
            self.assertEqual(
                parse_wear_list(original.read_text(encoding="utf-8")),
                ["0.2"],
            )
            self.assertEqual(
                parse_wear_list(remaining.read_text(encoding="utf-8")),
                ["0.2"],
            )

    def test_duplicate_wears_inside_one_file_are_preserved(self):
        self.assertEqual(
            extract_wears(
                "名称\t磨损\n"
                "P90 | 珊瑚挽歌 (略有磨损)\t0.2\n"
                "沙漠之鹰 | 薄荷折扇 (略有磨损)\t0.200"
            ),
            ["0.2", "0.200"],
        )

    def test_average_uses_sequential_float32_operations(self):
        values = [
            0.07394742965698242,
            0.08237010985612869,
            0.0557548888027668,
            0.05276418849825859,
            0.06517674028873444,
            0.06941068917512894,
            0.06452542543411255,
            0.0606020987033844,
            0.07134663313627243,
            0.07076850533485413,
        ]
        result = calculate_float32_average(values)
        total = float32(0.0)
        for value in values:
            total = float32(total + float32(value))
        expected = float32(total / float32(len(values)))
        self.assertEqual(result, expected)
        self.assertEqual(result, 0.06666666269302368)

    def test_wear_ranges_normalize_and_map_to_output(self):
        ranges = parse_wear_ranges("0", "0.12", "0.06", "0.80")
        result = calculate_output_float([0.06] * 10, ranges)
        input_width = float32(ranges.input_max - ranges.input_min)
        output_width = float32(ranges.output_max - ranges.output_min)
        total = float32(0.0)
        for _ in range(10):
            offset = float32(float32(0.06) - ranges.input_min)
            normalized = float32(offset / input_width)
            total = float32(total + normalized)
        average = float32(total / float32(10))
        expected = float32(
            ranges.output_min + float32(average * output_width)
        )
        self.assertEqual(result, expected)
        outcome = find_combo(
            wear_items_from_tokens(["0.06"] * 10),
            expected,
            1e-7,
            upper_bound=expected + 1e-7,
            wear_ranges=ranges,
        )
        self.assertIsNotNone(outcome.match)
        self.assertEqual(outcome.match.result_float, expected)

    def test_latest_0131452_groups_use_staged_float32(self):
        combos = (
            (
                "0.08776252716779709 0.08953690528869629 "
                "0.10257892310619354 0.10496662557125092 "
                "0.12217965722084045 0.12547919154167175 "
                "0.0865882933139801 0.08549807220697403 "
                "0.1254110187292099 0.12161494046449661"
            ),
            (
                "0.12811671197414398 0.12415411323308945 "
                "0.12580570578575134 0.12073046714067459 "
                "0.1129816472530365 0.08977217227220535 "
                "0.08763545006513596 0.08792341500520706 "
                "0.08986517786979675 0.0846312865614891"
            ),
            (
                "0.10854551941156387 0.10618201643228531 "
                "0.1238807812333107 0.12392660230398178 "
                "0.12602835893630981 0.08757197856903076 "
                "0.10452748090028763 0.08550563454627991 "
                "0.0804503932595253 0.10499735921621323"
            ),
        )
        target = float32_ceiling("0.1314520")
        upper_bound = float("0.1314521")
        ranges = parse_wear_ranges("0", "0.6", "0", "0.75")
        outcomes = [
            find_combo(
                wear_items_from_tokens(combo.split()),
                target,
                1e-7,
                upper_bound=upper_bound,
                wear_ranges=ranges,
            )
            for combo in combos
        ]
        self.assertIsNotNone(outcomes[0].match)
        self.assertEqual(outcomes[0].match.result_float, 0.13145200908184052)
        self.assertIsNone(outcomes[1].match)
        self.assertIsNone(outcomes[2].match)
        self.assertEqual(
            calculate_output_float(
                [item.value for item in wear_items_from_tokens(combos[1].split())],
                ranges,
            ),
            0.13145199418067932,
        )

    def test_target_is_rounded_up_and_lower_results_are_rejected(self):
        minimum = float32_ceiling("0.1314520")
        self.assertEqual(minimum, 0.13145200908184052)

        lower_items = wear_items_from_tokens(["0.13145199418067932"] * 10)
        lower_outcome = find_combo(lower_items, minimum, 1e-6)
        self.assertIsNone(lower_outcome.match)
        self.assertIsNone(lower_outcome.closest_checked)

        exact_items = wear_items_from_tokens(["0.125"] * 10)
        exact_outcome = find_combo(exact_items, float32_ceiling("0.125"), 0.0)
        self.assertIsNotNone(exact_outcome.match)
        self.assertEqual(exact_outcome.match.result_float, 0.125)

    def test_decimal_prefix_rejects_the_next_float32_value(self):
        target = float32_ceiling("0.06666666")
        upper_bound = float("0.06666667")

        accepted = wear_items_from_tokens(["0.06666666269302368"] * 10)
        accepted_outcome = find_combo(
            accepted, target, 1e-8, upper_bound=upper_bound
        )
        self.assertIsNotNone(accepted_outcome.match)

        next_value = wear_items_from_tokens(["0.06666667014360428"] * 10)
        rejected_outcome = find_combo(
            next_value, target, 1e-8, upper_bound=upper_bound
        )
        self.assertIsNone(rejected_outcome.match)

    def test_search_and_removal_renumber_next_inventory(self):
        items = wear_items_from_tokens(["0.1"] * 20)
        outcome = find_combo(items[:15], 0.1, 1e-8)
        self.assertIsNotNone(outcome.match)
        summary = synthesize_groups(
            items,
            target=0.1,
            precision=1e-8,
            combo_size=10,
            window_size=15,
            window_step=5,
            max_window_size=50,
        )
        self.assertEqual(len(summary.groups), 2)
        self.assertEqual(len(summary.groups[0].positions), 10)
        self.assertEqual(summary.groups[1].positions, tuple(range(1, 11)))
        self.assertEqual(len(summary.remaining), 0)

    def test_window_grows_by_step_and_resets_for_next_group(self):
        items = wear_items_from_tokens(
            [f"{0.01 + index * 0.0001:.4f}" for index in range(50)]
        )
        searched_window_sizes = []
        matched_groups = 0

        def fake_find_combo(
            window_items,
            target,
            precision,
            combo_size,
            upper_bound,
            wear_ranges,
        ):
            nonlocal matched_groups
            searched_window_sizes.append(len(window_items))
            should_match = (
                (matched_groups == 0 and len(window_items) == 40)
                or (matched_groups == 1 and len(window_items) == 30)
            )
            if should_match:
                matched_groups += 1
                combo = Combo(tuple(range(10)), target, 0.0)
                return SearchOutcome(combo, combo, 1, 0.01)
            return SearchOutcome(None, None, 1, 0.01)

        with patch(
            "src.float_calculator.find_combo", side_effect=fake_find_combo
        ):
            summary = synthesize_groups(
                items,
                target=0.1,
                precision=1e-8,
                combo_size=10,
                window_size=30,
                window_step=5,
                max_window_size=50,
                max_groups=2,
                upper_bound=0.2,
            )

        self.assertEqual(searched_window_sizes, [30, 35, 40, 30])
        self.assertEqual([group.window_used for group in summary.groups], [40, 30])
        self.assertEqual(summary.groups[0].candidates_checked, 3)
        self.assertEqual(summary.groups[1].candidates_checked, 1)

    def test_window_stops_at_configured_limit(self):
        items = wear_items_from_tokens(
            [f"{0.01 + index * 0.0001:.4f}" for index in range(60)]
        )
        searched_window_sizes = []

        def no_match(
            window_items,
            target,
            precision,
            combo_size,
            upper_bound,
            wear_ranges,
        ):
            searched_window_sizes.append(len(window_items))
            return SearchOutcome(None, None, 1, 0.01)

        with patch("src.float_calculator.find_combo", side_effect=no_match):
            summary = synthesize_groups(
                items,
                target=0.1,
                precision=1e-8,
                combo_size=10,
                window_size=30,
                window_step=5,
                max_window_size=50,
                upper_bound=0.2,
            )

        self.assertEqual(searched_window_sizes, [30, 35, 40, 45, 50])
        self.assertEqual(len(summary.groups), 0)
        self.assertEqual(len(summary.remaining), 60)
        self.assertIn("配置上限前 50 件", summary.stop_reason)

    def test_extractor_and_calculator_work_through_list_file(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            page = root / "page.txt"
            original = root / "original.txt"
            remaining = root / "remaining.txt"
            result = root / "result.txt"
            values = [f"{0.091 + index * 0.001:.3f}" for index in range(20)]
            page.write_text(
                "名称\t磨损\n"
                + "\n".join(
                    f"P90 | 珊瑚挽歌 (略有磨损)\t{value}"
                    for value in values
                )
                + "\n",
                encoding="utf-8",
            )

            extraction = extract_file(page, original, remaining)
            self.assertEqual(extraction.count, 20)
            self.assertEqual(len(parse_wear_list(remaining.read_text(encoding="utf-8"))), 20)

            execution = calculate_file(
                remaining_path=remaining,
                result_path=result,
                requested_target="0.1",
                precision=0.02,
                combo_size=10,
                window_size=15,
                window_step=5,
                max_window_size=50,
                max_groups=None,
                output_min="0",
                output_max="0.6",
            )
            self.assertEqual(len(execution.summary.groups), 2)
            self.assertEqual(remaining.read_text(encoding="utf-8"), "")
            self.assertIn("第 2 组", result.read_text(encoding="utf-8"))

    def test_named_extraction_and_calculation_use_database_end_to_end(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            page = root / "page.tsv"
            original = root / "original.txt"
            remaining = root / "remaining.txt"
            result = root / "result.txt"
            values = [f"{0.060 + index * 0.001:.3f}" for index in range(10)]
            page.write_text(
                "名称\t磨损\n"
                + "\n".join(
                    f"P90 | 珊瑚挽歌 (略有磨损)\t{value}"
                    for value in values
                )
                + "\n",
                encoding="utf-8",
            )

            extract_file(page, original, remaining)
            loaded = load_wear_items(remaining)
            output_ranges = parse_wear_ranges("0", "1", "0", "0.75")
            expected = calculate_output_float(loaded, output_ranges)
            execution = calculate_file(
                remaining_path=remaining,
                result_path=result,
                requested_target=format(Decimal.from_float(expected), "f"),
                precision=1e-7,
                combo_size=10,
                window_size=10,
                window_step=5,
                max_window_size=10,
                max_groups=1,
                output_min="0",
                output_max="0.75",
            )

            self.assertEqual(len(execution.summary.groups), 1)
            self.assertEqual(
                execution.summary.groups[0].result_float,
                expected,
            )
            report = result.read_text(encoding="utf-8")
            self.assertIn("automatically loaded per skin", report)
            self.assertIn("P90 | 珊瑚挽歌 (略有磨损)", report)

    def test_multiple_name_wear_files_are_merged_in_file_order(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            page1 = root / "page1.txt"
            page2 = root / "page2.txt"
            original = root / "original.txt"
            remaining = root / "remaining.txt"
            page1.write_text(
                "名称\t磨损\n"
                "P90 | 珊瑚挽歌 (略有磨损)\t0.1\n"
                "沙漠之鹰 | 薄荷折扇 (略有磨损)\t0.2\n",
                encoding="utf-8",
            )
            page2.write_text(
                "名称\t磨损\n"
                "P2000 | 皇家巴洛克 (略有磨损)\t0.3\n"
                "P90 | 珊瑚挽歌 (略有磨损)\t0.4\n",
                encoding="utf-8",
            )

            summary = extract_files((page1, page2), original, remaining)

            self.assertEqual(summary.count, 4)
            self.assertEqual(summary.file_counts, (2, 2))
            self.assertEqual(summary.tokens, ("0.1", "0.2", "0.3", "0.4"))
            self.assertEqual(
                parse_wear_list(remaining.read_text(encoding="utf-8")),
                ["0.1", "0.2", "0.3", "0.4"],
            )

    def test_duplicate_wears_across_files_are_preserved(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            page1 = root / "page1.txt"
            page2 = root / "page2.txt"
            original = root / "original.txt"
            remaining = root / "remaining.txt"
            page1.write_text(
                "名称\t磨损\nP90 | 珊瑚挽歌 (略有磨损)\t0.1\n",
                encoding="utf-8",
            )
            page2.write_text(
                "名称\t磨损\n沙漠之鹰 | 薄荷折扇 (略有磨损)\t0.100\n",
                encoding="utf-8",
            )
            summary = extract_files((page1, page2), original, remaining)

            self.assertEqual(summary.tokens, ("0.1", "0.100"))
            self.assertEqual(
                parse_wear_list(original.read_text(encoding="utf-8")),
                ["0.1", "0.100"],
            )
            self.assertEqual(
                parse_wear_list(remaining.read_text(encoding="utf-8")),
                ["0.1", "0.100"],
            )

    def test_prefix_filter_removes_every_matching_item(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            page = root / "page.txt"
            original = root / "original.txt"
            remaining = root / "remaining.txt"
            page.write_text(
                "\n".join(
                    (
                        "名称\t磨损",
                        "P90 | 珊瑚挽歌 (略有磨损)\t0.13145201",
                        "P90 | 珊瑚挽歌 (略有磨损)\t0.13145201",
                        "P90 | 珊瑚挽歌 (略有磨损)\t0.131452001",
                        "P90 | 珊瑚挽歌 (略有磨损)\t0.066666661",
                        "P90 | 珊瑚挽歌 (略有磨损)\t0.520131499",
                        "P90 | 珊瑚挽歌 (略有磨损)\t0.1314521",
                    )
                ),
                encoding="utf-8",
            )

            summary = extract_file(
                page,
                original,
                remaining,
                ("0.1314520", "0.06666666", "0.5201314"),
            )

            self.assertEqual(summary.extracted_count, 6)
            self.assertEqual(summary.count, 1)
            self.assertEqual(summary.tokens, ("0.1314521",))
            self.assertEqual(len(summary.excluded_tokens), 5)
            self.assertEqual(
                parse_wear_list(original.read_text(encoding="utf-8")),
                ["0.1314521"],
            )
            self.assertEqual(
                parse_wear_list(remaining.read_text(encoding="utf-8")),
                ["0.1314521"],
            )


if __name__ == "__main__":
    unittest.main()
