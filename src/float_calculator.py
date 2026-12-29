"""独立模块：读取磨损列表并搜索 IEEE754 float32 合成组合。"""

from __future__ import annotations

import argparse
import bisect
import itertools
import math
import struct
import sys
import time
from dataclasses import dataclass
from decimal import Decimal, DecimalException
from pathlib import Path
from types import ModuleType
from typing import Callable, Iterable, List, Optional, Sequence, Tuple, Union

from .app_config import config_path, load_settings
from .skin_range_db import SkinRangeDatabase
from .wear_list_io import WearListEntry, read_wear_entries, write_wear_entries


CALCULATOR_CONFIG = (
    "REMAINING_LIST_FILE",
    "RESULT_FILE",
    "COMBO_SIZE",
    "WINDOW_SIZE",
    "WINDOW_STEP",
    "MAX_WINDOW_SIZE",
    "MAX_GROUPS",
)


@dataclass(frozen=True)
class WearItem:
    """一件待合成物品；text 用于输出，value 是游戏存储的 binary32。"""

    text: str
    value: float
    name: Optional[str] = None
    input_min: Optional[float] = None
    input_max: Optional[float] = None


@dataclass(frozen=True)
class WearRanges:
    """共享输入范围用于旧格式兼容；命名输入优先使用每件皮肤自己的范围。"""

    input_min: float
    input_max: float
    output_min: float
    output_max: float


@dataclass(frozen=True)
class Combo:
    indices: Tuple[int, ...]
    result_float: float
    difference: float


@dataclass(frozen=True)
class SearchOutcome:
    match: Optional[Combo]
    closest_checked: Optional[Combo]
    candidates_checked: int
    seconds: float


class SearchCancelled(Exception):
    """Raised when a caller asks an in-progress combination search to stop."""


def _raise_if_cancelled(should_stop: Optional[Callable[[], bool]]) -> None:
    if should_stop is not None and should_stop():
        raise SearchCancelled("计算已停止")


@dataclass(frozen=True)
class GroupResult:
    group_number: int
    positions: Tuple[int, ...]
    items: Tuple[WearItem, ...]
    result_float: float
    difference: float
    window_used: int
    candidates_checked: int
    seconds: float
    remaining_after: int


@dataclass(frozen=True)
class RunSummary:
    groups: Tuple[GroupResult, ...]
    remaining: Tuple[WearItem, ...]
    stop_reason: str
    closest_on_stop: Optional[Combo]


@dataclass(frozen=True)
class CalculationExecution:
    summary: RunSummary
    target: float
    precision: float
    wear_ranges: WearRanges
    result_path: Path
    remaining_path: Path


def float32(value: float) -> float:
    """把一个数或一次运算结果舍入为 IEEE754 binary32。"""

    return struct.unpack("<f", struct.pack("<f", float(value)))[0]


def float32_ceiling(value: object) -> float:
    """返回不小于十进制输入的最小 IEEE754 binary32。"""

    try:
        decimal_value = Decimal(str(value))
    except DecimalException as exc:
        raise ValueError("期望磨损必须是 0 到 1 之间的有限数值") from exc
    if not decimal_value.is_finite() or not Decimal(0) <= decimal_value <= Decimal(1):
        raise ValueError("期望磨损必须是 0 到 1 之间的有限数值")

    candidate = float32(float(decimal_value))
    if Decimal.from_float(candidate) < decimal_value:
        bits = struct.unpack("<I", struct.pack("<f", candidate))[0]
        candidate = struct.unpack("<f", struct.pack("<I", bits + 1))[0]
    return candidate


def parse_wear_ranges(
    input_min: object,
    input_max: object,
    output_min: object,
    output_max: object,
) -> WearRanges:
    """验证四个十进制上下限，并转换为游戏实际保存的 binary32 常量。"""

    labels = (
        ("输入饰品最小磨损", input_min),
        ("输入饰品最大磨损", input_max),
        ("输出饰品最小磨损", output_min),
        ("输出饰品最大磨损", output_max),
    )
    converted = []
    for label, value in labels:
        try:
            decimal_value = Decimal(str(value))
        except DecimalException as exc:
            raise ValueError(f"{label}必须是 0 到 1 之间的有限数值") from exc
        if (
            not decimal_value.is_finite()
            or decimal_value < Decimal(0)
            or decimal_value > Decimal(1)
        ):
            raise ValueError(f"{label}必须是 0 到 1 之间的有限数值")
        converted.append(float32(float(decimal_value)))

    ranges = WearRanges(*converted)
    if ranges.input_max <= ranges.input_min:
        raise ValueError("输入饰品最大磨损必须大于最小磨损")
    if ranges.output_max <= ranges.output_min:
        raise ValueError("输出饰品最大磨损必须大于最小磨损")
    return ranges


def wear_items_from_tokens(tokens: Iterable[str]) -> List[WearItem]:
    """在计算模块边界处才把十进制文本转换为 binary32。"""

    items: List[WearItem] = []
    for token in tokens:
        parsed = float(token)
        if not math.isfinite(parsed) or not 0.0 <= parsed <= 1.0:
            raise ValueError(f"发现不合法的磨损值: {token}")
        items.append(WearItem(text=token, value=float32(parsed)))
    return items


def load_wear_items(
    path: Path,
    database: Optional[SkinRangeDatabase] = None,
) -> List[WearItem]:
    """读取工作列表；有名称时自动查询每件皮肤自己的磨损区间。"""

    entries = read_wear_entries(path)
    if any(entry.name is not None for entry in entries):
        if not all(entry.name is not None for entry in entries):
            raise ValueError("磨损工作列表不能混合有名称和无名称的记录")
        if database is None:
            database = SkinRangeDatabase()

    items: List[WearItem] = []
    missing_names: List[str] = []
    for entry in entries:
        parsed = float(entry.token)
        if not math.isfinite(parsed) or not 0.0 <= parsed <= 1.0:
            raise ValueError(f"发现不合法的磨损值: {entry.token}")

        if entry.name is None:
            items.append(WearItem(text=entry.token, value=float32(parsed)))
            continue

        assert database is not None
        skin_range = database.lookup(entry.name)
        if skin_range is None:
            if entry.name not in missing_names:
                missing_names.append(entry.name)
            continue
        items.append(
            WearItem(
                text=entry.token,
                value=float32(parsed),
                name=entry.name,
                input_min=float32(skin_range.minimum),
                input_max=float32(skin_range.maximum),
            )
        )

    if missing_names:
        preview = "、".join(f"“{name}”" for name in missing_names[:8])
        suffix = "……" if len(missing_names) > 8 else ""
        raise ValueError(
            f"皮肤磨损数据库中找不到 {len(missing_names)} 种名称："
            f"{preview}{suffix}。请运行 python -m scripts.update_skin_ranges 更新数据库"
        )
    return items


def write_wear_items(path: Path, items: Sequence[WearItem]) -> None:
    write_wear_entries(
        path,
        tuple(WearListEntry(name=item.name, token=item.text) for item in items),
    )


def _item_input_range(
    item: WearItem,
    wear_ranges: WearRanges,
) -> Tuple[float, float]:
    if item.input_min is not None and item.input_max is not None:
        return item.input_min, item.input_max
    return wear_ranges.input_min, wear_ranges.input_max


def _normalized_item_value(item: WearItem, wear_ranges: WearRanges) -> float:
    input_min, input_max = _item_input_range(item, wear_ranges)
    input_width = float32(input_max - input_min)
    input_offset = float32(item.value - input_min)
    return float32(input_offset / input_width)


def _output_from_normalized_total(
    normalized_total: float, count: int, wear_ranges: WearRanges,
) -> float:
    output_width = float32(wear_ranges.output_max - wear_ranges.output_min)
    normalized_average = float32(normalized_total / float32(count))
    scaled_output = float32(normalized_average * output_width)
    return float32(wear_ranges.output_min + scaled_output)


def output_interval_is_reachable(
    lower: Decimal, upper: Decimal, wear_ranges: WearRanges, combo_size: int = 10,
) -> bool:
    """Check the final float32 sum/average/output mapping, independent of inventory.

    The mapping is monotone over nonnegative float32 totals in [0, combo_size].
    A binary search finds the first output at or above the inclusive lower bound;
    it must also be below the exclusive upper bound. Passing this necessary check
    does not imply that the inventory can supply a corresponding combination.
    """
    if not lower.is_finite() or not upper.is_finite() or lower >= upper:
        return False
    if combo_size <= 0:
        raise ValueError("COMBO_SIZE 必须大于 0")

    def output(bits: int) -> Decimal:
        total = struct.unpack("<f", struct.pack("<I", bits))[0]
        return Decimal.from_float(_output_from_normalized_total(total, combo_size, wear_ranges))

    start = 0
    end = struct.unpack("<I", struct.pack("<f", float32(combo_size)))[0]
    while start < end:
        middle = (start + end) // 2
        if output(middle) < lower:
            start = middle + 1
        else:
            end = middle
    first = output(start)
    return lower <= first < upper


def calculate_output_float(
    values: Iterable[Union[float, WearItem]],
    wear_ranges: Optional[WearRanges] = None,
) -> float:
    """按游戏规则逐步执行 binary32 归一化、累加、平均和输出映射。"""

    raw_values = tuple(values)
    if not raw_values:
        raise ValueError("不能计算空组合的平均磨损")

    if wear_ranges is None:
        wear_ranges = WearRanges(0.0, 1.0, 0.0, 1.0)

    normalized_total = float32(0.0)
    for value in raw_values:
        item = (
            value
            if isinstance(value, WearItem)
            else WearItem(text=repr(value), value=float32(value))
        )
        normalized = _normalized_item_value(item, wear_ranges)
        normalized_total = float32(normalized_total + normalized)

    return _output_from_normalized_total(normalized_total, len(raw_values), wear_ranges)


def calculate_float32_average(values: Iterable[float]) -> float:
    """兼容旧调用名：按游戏规则逐步执行 binary32 运算。"""

    return calculate_output_float(values)


def format_wear(value: float, digits: Optional[int] = 15) -> str:
    """将磨损或精度格式化为普通十进制小数，避免极低数值退化为科学计数法。"""

    if not math.isfinite(value):
        return repr(value) if digits is None else format(value, f".{digits}g")
    if value == 0.0:
        return "0"
    token = repr(value) if digits is None else format(value, f".{digits}g")
    return format(Decimal(token).normalize(), "f")


def _display_number(value: float) -> str:
    return format_wear(value, 15)


def _normalized_average_for_output(
    output: float,
    wear_ranges: WearRanges,
) -> float:
    """把输出磨损反推为需要的归一化输入平均值。"""

    return (
        (output - wear_ranges.output_min)
        / (wear_ranges.output_max - wear_ranges.output_min)
    )


def _safe_real_sum_radius(
    combo_size: int,
    precision: float,
    wear_ranges: WearRanges,
) -> float:
    """归一化 MITM 初筛半径；覆盖逐步 binary32 舍入误差。"""

    output_width = wear_ranges.output_max - wear_ranges.output_min
    target_interval_radius = combo_size * precision / output_width
    # 使用偏保守的归一化半径覆盖：每件归一化、逐项累加、除法，以及
    # 输出范围很窄时映射阶段的绝对 float32 误差被放大的情况。
    staged_float32_radius = (
        combo_size * (2.0 ** -20)
        + combo_size * (2.0 ** -20) / output_width
    )
    return target_interval_radius + staged_float32_radius + 1e-12


def _subset_entries(
    values: Sequence[float], count: int, should_stop: Optional[Callable[[], bool]] = None
) -> Tuple[List[float], List[Tuple[int, ...]]]:
    entries: List[Tuple[float, Tuple[int, ...]]] = []
    for index, indices in enumerate(itertools.combinations(range(len(values)), count)):
        if index % 1024 == 0:
            _raise_if_cancelled(should_stop)
        real_sum = sum(values[index] for index in indices)
        entries.append((real_sum, indices))
    entries.sort(key=lambda entry: entry[0])
    return [entry[0] for entry in entries], [entry[1] for entry in entries]


def find_combo(
    items: Sequence[WearItem],
    target: float,
    precision: float,
    combo_size: int = 10,
    upper_bound: Optional[float] = None,
    wear_ranges: Optional[WearRanges] = None,
    combination_validator: Optional[Callable[[Tuple[int, ...]], bool]] = None,
    should_stop: Optional[Callable[[], bool]] = None,
) -> SearchOutcome:
    """折半搜索一组组合；结果只能位于目标下限及其精度上限之间。"""

    started = time.perf_counter()
    _raise_if_cancelled(should_stop)
    # 调用方传入的 target 已经是向上转换后的 float32 下限。
    target = float32(target)
    if combo_size <= 0:
        raise ValueError("COMBO_SIZE 必须大于 0")
    if not math.isfinite(target) or not 0.0 <= target <= 1.0:
        raise ValueError("期望磨损必须是 0 到 1 之间的有限数值")
    if not math.isfinite(precision) or precision < 0:
        raise ValueError("精度必须是大于或等于 0 的有限数值")
    if upper_bound is not None:
        if not math.isfinite(upper_bound) or upper_bound <= target:
            raise ValueError("结果区间上限必须大于目标下限")
    if wear_ranges is None:
        wear_ranges = WearRanges(0.0, 1.0, 0.0, 1.0)
    if len(items) < combo_size:
        return SearchOutcome(None, None, 0, time.perf_counter() - started)

    values = [
        (
            item.value - _item_input_range(item, wear_ranges)[0]
        )
        / (
            _item_input_range(item, wear_ranges)[1]
            - _item_input_range(item, wear_ranges)[0]
        )
        for item in items
    ]
    split = len(values) // 2
    left_values = values[:split]
    right_values = values[split:]
    left_count_min = max(0, combo_size - len(right_values))
    left_count_max = min(combo_size, len(left_values))
    target_total = _normalized_average_for_output(target, wear_ranges) * combo_size
    radius = _safe_real_sum_radius(combo_size, precision, wear_ranges)

    right_cache = {}
    for left_count in range(left_count_min, left_count_max + 1):
        right_count = combo_size - left_count
        if right_count not in right_cache:
            right_cache[right_count] = _subset_entries(
                right_values, right_count, should_stop
            )

    closest: Optional[Combo] = None
    candidates_checked = 0

    for left_count in range(left_count_min, left_count_max + 1):
        _raise_if_cancelled(should_stop)
        right_count = combo_size - left_count
        right_sums, right_indices = right_cache[right_count]

        for left_index, left_indices in enumerate(
            itertools.combinations(range(len(left_values)), left_count)
        ):
            if left_index % 128 == 0:
                _raise_if_cancelled(should_stop)
            left_sum = sum(left_values[index] for index in left_indices)
            wanted_right = target_total - left_sum
            begin = bisect.bisect_left(right_sums, wanted_right - radius)
            end = bisect.bisect_right(right_sums, wanted_right + radius)

            for candidate_index, position in enumerate(range(begin, end)):
                if candidate_index % 64 == 0:
                    _raise_if_cancelled(should_stop)
                combined_indices = left_indices + tuple(
                    split + index for index in right_indices[position]
                )
                if combination_validator is not None and not combination_validator(
                    combined_indices
                ):
                    continue
                result = calculate_output_float(
                    (items[index] for index in combined_indices),
                    wear_ranges,
                )
                candidates_checked += 1

                # target 是允许结果的下限。即使低侧结果的绝对误差很小，也不能采用。
                if result < target or (
                    upper_bound is not None and result >= upper_bound
                ):
                    continue

                difference = result - target
                candidate = Combo(combined_indices, result, difference)

                if closest is None or (difference, combined_indices) < (
                    closest.difference,
                    closest.indices,
                ):
                    closest = candidate

                if difference == 0.0:
                    return SearchOutcome(
                        candidate,
                        candidate,
                        candidates_checked,
                        time.perf_counter() - started,
                    )

    if upper_bound is None:
        # 保留供直接调用此函数的旧行为；配置入口始终传入十进制前缀上限。
        match = (
            closest
            if closest is not None and closest.difference <= precision
            else None
        )
    else:
        match = closest
    return SearchOutcome(
        match,
        closest,
        candidates_checked,
        time.perf_counter() - started,
    )


def synthesize_groups(
    source_items: Sequence[WearItem],
    target: float,
    precision: float,
    combo_size: int,
    window_size: int,
    window_step: int,
    max_window_size: int,
    max_groups: Optional[int] = None,
    remaining_path: Optional[Path] = None,
    upper_bound: Optional[float] = None,
    wear_ranges: Optional[WearRanges] = None,
) -> RunSummary:
    """滚动搜索、删除已用物品，并以新列表重新计算下一组的位置编号。"""

    if window_size < combo_size:
        raise ValueError("WINDOW_SIZE 不能小于 COMBO_SIZE")
    if window_step <= 0:
        raise ValueError("WINDOW_STEP 必须大于 0")
    if max_window_size < window_size:
        raise ValueError("MAX_WINDOW_SIZE 不能小于 WINDOW_SIZE")
    if max_groups is not None and max_groups <= 0:
        raise ValueError("MAX_GROUPS 必须是正整数或 None")
    if wear_ranges is None:
        wear_ranges = WearRanges(0.0, 1.0, 0.0, 1.0)

    remaining = list(source_items)
    groups: List[GroupResult] = []
    closest_on_stop: Optional[Combo] = None

    if remaining_path is not None:
        write_wear_items(remaining_path, remaining)

    while True:
        if max_groups is not None and len(groups) >= max_groups:
            stop_reason = f"已达到 MAX_GROUPS={max_groups}。"
            break
        if len(remaining) < combo_size:
            stop_reason = f"只剩 {len(remaining)} 件，不足 {combo_size} 件。"
            break

        # 每一组都重新从 WINDOW_SIZE 开始，未命中就按 WINDOW_STEP 扩展，
        # 直到找到组合、搜索全部剩余物品，或到达 MAX_WINDOW_SIZE。
        window_limit = min(max_window_size, len(remaining))
        window_used = min(window_size, window_limit)
        total_candidates_checked = 0
        total_search_seconds = 0.0
        while True:
            outcome = find_combo(
                remaining[:window_used],
                target,
                precision,
                combo_size,
                upper_bound,
                wear_ranges,
            )
            total_candidates_checked += outcome.candidates_checked
            total_search_seconds += outcome.seconds

            if outcome.match is not None or window_used >= window_limit:
                break
            window_used = min(window_used + window_step, window_limit)

        if outcome.match is None:
            closest_on_stop = outcome.closest_checked
            if window_limit < len(remaining):
                stop_reason = (
                    f"已按每次增加 {window_step} 件搜索到配置上限前 "
                    f"{window_limit} 件，没有满足目标小数前缀的组合。"
                )
            else:
                stop_reason = (
                    f"已按每次增加 {window_step} 件搜索到当前全部 "
                    f"{window_limit} 件，没有满足目标小数前缀的组合。"
                )
            break

        match = outcome.match
        selected_items = tuple(remaining[index] for index in match.indices)
        positions = tuple(index + 1 for index in match.indices)
        selected_index_set = set(match.indices)
        remaining = [
            item for index, item in enumerate(remaining) if index not in selected_index_set
        ]

        groups.append(
            GroupResult(
                group_number=len(groups) + 1,
                positions=positions,
                items=selected_items,
                result_float=match.result_float,
                difference=match.difference,
                window_used=window_used,
                candidates_checked=total_candidates_checked,
                seconds=total_search_seconds,
                remaining_after=len(remaining),
            )
        )

        if remaining_path is not None:
            write_wear_items(remaining_path, remaining)

    return RunSummary(tuple(groups), tuple(remaining), stop_reason, closest_on_stop)


def format_results(
    summary: RunSummary,
    target: float,
    precision: float,
    wear_ranges: WearRanges,
    requested_target: Optional[str] = None,
) -> str:
    if requested_target is None:
        requested_target = repr(target)
    all_items = tuple(
        item for group in summary.groups for item in group.items
    ) + summary.remaining
    named_ranges = {}
    for item in all_items:
        if (
            item.name is not None
            and item.input_min is not None
            and item.input_max is not None
        ):
            named_ranges[item.name] = (item.input_min, item.input_max)
    lines = [
        f"Requested Target: {requested_target}",
        f"Minimum allowed float32: {target!r}",
        f"Decimal prefix width: {_display_number(precision)}",
        (
            "Input wear ranges: automatically loaded per skin"
            if named_ranges
            else f"Input wear range: [{wear_ranges.input_min!r}, {wear_ranges.input_max!r}]"
        ),
        *(
            f"  {name}: [{minimum!r}, {maximum!r}]"
            for name, (minimum, maximum) in named_ranges.items()
        ),
        f"Output wear range: [{wear_ranges.output_min!r}, {wear_ranges.output_max!r}]",
        "目标约束: 合成 Float 必须落在 [Requested Target, Requested Target + Precision) 内。",
        "区间上限不包含在内，因此结果必须保持 Requested Target 的小数前缀。",
        "计算规则: 输入磨损及上下限按 IEEE754 float32 读取；归一化、逐项累加、",
        "除以数量及输出范围映射的每一步都执行 IEEE754 float32 舍入。",
        "",
    ]

    requested_decimal = Decimal(requested_target)

    for group in summary.groups:
        lines.extend(
            [
                f"第 {group.group_number} 组",
                f"Float: {group.result_float!r}",
                f"Difference above minimum: {group.difference:.17g}",
                "Above requested target: "
                + format(Decimal.from_float(group.result_float) - requested_decimal, ".17g"),
                "Positions: " + ", ".join(str(value) for value in group.positions),
                "Combo: "
                + " + ".join(
                    (
                        f"{item.name}: {item.text}"
                        if item.name is not None
                        else item.text
                    )
                    for item in group.items
                ),
                "Raw input average: "
                + format(
                    sum(item.value for item in group.items) / len(group.items),
                    ".17g",
                ),
                "Items:",
                *(
                    (
                        f"  {position}: {item.name} - {item.text} "
                        f"[{item.input_min!r}, {item.input_max!r}]"
                        if item.name is not None
                        else f"  {position}: {item.text}"
                    )
                    for position, item in zip(group.positions, group.items)
                ),
                f"Window: {group.window_used}",
                f"Remaining: {group.remaining_after}",
                f"Search: 检查 {group.candidates_checked} 个候选，{group.seconds:.3f} 秒",
                "",
            ]
        )

    lines.append("停止原因: " + summary.stop_reason)
    if summary.closest_on_stop is not None:
        lines.extend(
            [
                f"停止时最接近的 Float: {summary.closest_on_stop.result_float!r}",
                "停止时最接近的 Difference above minimum: "
                f"{summary.closest_on_stop.difference:.17g}",
                "停止时最接近的位置: "
                + ", ".join(
                    str(index + 1) for index in summary.closest_on_stop.indices
                ),
            ]
        )
    return "\n".join(lines) + "\n"


def calculate_file(
    remaining_path: Path,
    result_path: Path,
    requested_target: str,
    precision: float,
    combo_size: int,
    window_size: int,
    window_step: int,
    max_window_size: int,
    max_groups: Optional[int],
    input_min: object = "0",
    input_max: object = "1",
    output_min: object = "0",
    output_max: object = "1",
) -> CalculationExecution:
    """运行计算；命名输入自动使用数据库区间，旧纯数字列表使用共享区间。"""

    items = load_wear_items(remaining_path)
    wear_ranges = parse_wear_ranges(
        input_min,
        input_max,
        output_min,
        output_max,
    )
    outside_range = []
    for item in items:
        item_min, item_max = _item_input_range(item, wear_ranges)
        if item.value < item_min or item.value > item_max:
            outside_range.append(
                (
                    f"{item.name}: {item.text}（允许 {item_min!r}～{item_max!r}）"
                    if item.name is not None
                    else item.text
                )
            )
    if outside_range:
        preview = ", ".join(outside_range[:3])
        suffix = "……" if len(outside_range) > 3 else ""
        raise ValueError(
            f"有 {len(outside_range)} 个输入磨损超出其皮肤磨损区间："
            f"{preview}{suffix}"
        )
    target = float32_ceiling(requested_target)
    try:
        requested_decimal = Decimal(requested_target)
        decimal_width = Decimal(str(precision))
    except DecimalException as exc:
        raise ValueError("期望磨损和精度必须是有限十进制数值") from exc
    upper_decimal = requested_decimal + decimal_width
    upper_bound = float(upper_decimal)
    if (
        not requested_decimal.is_finite()
        or not decimal_width.is_finite()
        or decimal_width <= 0
        or upper_bound <= target
    ):
        raise ValueError("精度必须使期望磨损加精度大于允许的 float32 下限")
    if target < wear_ranges.output_min or target > wear_ranges.output_max:
        raise ValueError("期望磨损必须位于输出饰品的磨损上下限内")
    summary = synthesize_groups(
        items,
        target=target,
        precision=precision,
        combo_size=combo_size,
        window_size=window_size,
        window_step=window_step,
        max_window_size=max_window_size,
        max_groups=max_groups,
        remaining_path=remaining_path,
        upper_bound=upper_bound,
        wear_ranges=wear_ranges,
    )
    result_path.write_text(
        format_results(
            summary,
            target,
            precision,
            wear_ranges,
            requested_target,
        ),
        encoding="utf-8",
    )
    return CalculationExecution(
        summary,
        target,
        precision,
        wear_ranges,
        result_path,
        remaining_path,
    )


def run_from_config(
    settings: Optional[ModuleType] = None,
    announce: bool = True,
    result_path_override: Optional[Path] = None,
    requested_target: Optional[object] = None,
    precision: Optional[object] = None,
    input_min: object = "0",
    input_max: object = "1",
    output_min: object = "0",
    output_max: object = "1",
) -> CalculationExecution:
    """使用 config.py 的文件/搜索配置和本次运行输入的磨损参数。"""

    if settings is None:
        settings = load_settings(CALCULATOR_CONFIG)
    if requested_target is None:
        requested_target = getattr(settings, "TARGET_FLOAT", None)
    if precision is None:
        precision = getattr(settings, "PRECISION", None)
    if requested_target is None or precision is None:
        raise ValueError("本次运行必须提供期望磨损和精度")
    remaining = config_path(settings.REMAINING_LIST_FILE)
    result = result_path_override or config_path(settings.RESULT_FILE)
    if getattr(settings, "INPUT_FILE", None):
        source = config_path(settings.INPUT_FILE)
        if source.exists():
            entries = read_wear_entries(source)
        else:
            if announce:
                print(f"未找到 {source}，使用模拟数据演示（每件磨损 0.2）。")
            entries = [WearListEntry(None, "0.2")] * int(settings.COMBO_SIZE)
            remaining = remaining.with_name("demo-remaining.txt")
            if result_path_override is None:
                result = result.with_name("demo-result.txt")
        if len({path.resolve() for path in (source, remaining, result)}) != 3:
            raise ValueError("输入文件、剩余列表和结果文件必须使用不同路径")
        remaining.parent.mkdir(parents=True, exist_ok=True)
        result.parent.mkdir(parents=True, exist_ok=True)
        write_wear_entries(remaining, entries)
    execution = calculate_file(
        remaining_path=remaining,
        result_path=result,
        requested_target=str(requested_target),
        precision=float(precision),
        combo_size=int(settings.COMBO_SIZE),
        window_size=int(settings.WINDOW_SIZE),
        window_step=int(settings.WINDOW_STEP),
        max_window_size=int(settings.MAX_WINDOW_SIZE),
        max_groups=settings.MAX_GROUPS,
        input_min=input_min,
        input_max=input_max,
        output_min=output_min,
        output_max=output_max,
    )

    if announce:
        for group in execution.summary.groups:
            print(
                f"第 {group.group_number} 组: Float={group.result_float!r} | "
                f"位置={', '.join(map(str, group.positions))}"
            )
        print(
            f"共生成 {len(execution.summary.groups)} 组，"
            f"剩余 {len(execution.summary.remaining)} 件。"
        )
        print("停止原因: " + execution.summary.stop_reason)
        print(f"结果文件: {execution.result_path}")
        print(f"剩余列表: {execution.remaining_path}")
    return execution


def prompt_calculation_parameters(
    target: Optional[str] = None,
    precision: Optional[str] = None,
    output_min: Optional[str] = None,
    output_max: Optional[str] = None,
) -> Tuple[str, str, str, str]:
    """只为没有通过命令行提供的本次运行参数显示交互提示。"""

    supplied = (target, precision, output_min, output_max)
    if any(value is None for value in supplied):
        print("")
        print("输入皮肤磨损区间将按名称从本地数据库自动读取。")
        print("请输入本次合成参数（目标区间填写 0 到 1 之间的数值）：")
    values = (
        target if target is not None else input("期望输出磨损: ").strip(),
        precision if precision is not None else input("允许精度/区间宽度: ").strip(),
        output_min if output_min is not None else input("目标皮肤最小磨损: ").strip(),
        output_max if output_max is not None else input("目标皮肤最大磨损: ").strip(),
    )
    if any(not value for value in values):
        raise ValueError("四项合成参数都必须填写")
    return values


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--result-file",
        help="可选：覆盖 config.py 的结果文件路径，供交互入口生成日期文件",
    )
    parser.add_argument("--target-float", help="期望输出磨损")
    parser.add_argument("--precision", help="允许精度/目标区间宽度")
    parser.add_argument("--output-min", help="目标皮肤最小磨损")
    parser.add_argument("--output-max", help="目标皮肤最大磨损")
    args = parser.parse_args(argv)
    try:
        result_path = config_path(args.result_file) if args.result_file else None
        parameters = prompt_calculation_parameters(
            target=args.target_float,
            precision=args.precision,
            output_min=args.output_min,
            output_max=args.output_max,
        )
        run_from_config(
            result_path_override=result_path,
            requested_target=parameters[0],
            precision=parameters[1],
            output_min=parameters[2],
            output_max=parameters[3],
        )
        return 0
    except (OSError, ValueError, OverflowError) as exc:
        print(f"计算失败: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
