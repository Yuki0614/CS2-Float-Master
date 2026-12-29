"""Search contracts against a fresh GC inventory snapshot."""

from __future__ import annotations

import math
import random
import bisect
import itertools
from collections import defaultdict
from decimal import Decimal, localcontext
from typing import Any, Callable

from .float_calculator import (
    SearchCancelled, WearRanges, _normalized_item_value, _safe_real_sum_radius,
    calculate_output_float, float32_ceiling, format_wear, output_interval_is_reachable, parse_wear_ranges,
)
from .skin_range_db import TRACKED, SkinRangeDatabase, SkinRecord, skin_variant
from .tradeup import ResolvedInput, _contract_class, calculate_contract, resolve_inputs


class TargetIntervalUnreachable(ValueError):
    """The requested interval cannot be produced, regardless of inventory."""


class NoMatchingCombination(ValueError):
    """An inventory search finished without a usable contract."""


def _sample_combo(sample: list[ResolvedInput], target: float, upper_bound: float,
                  ranges: WearRanges, should_stop: Callable[[], bool] | None,
                  combination_validator: Callable[[tuple[int, ...]], bool] | None = None,
                  ) -> tuple[tuple[int, ...] | None, float, int]:
    """Cover every ten-item subset; return immediately on the first valid match."""
    def check_cancelled() -> None:
        if should_stop and should_stop():
            raise SearchCancelled("计算已停止")

    check_cancelled()
    if len(sample) < 10:
        return None, 0.0, 0
    half = len(sample) // 2
    values = [_normalized_item_value(v.item, ranges) for v in sample]
    wanted_total = (target - ranges.output_min) / (ranges.output_max - ranges.output_min) * 10
    # A real-valued subset sum is only a coarse filter. Allow for staged float32
    # rounding before checking the exact output, so filtering cannot omit a match.
    radius = _safe_real_sum_radius(10, upper_bound - target, ranges)
    left_values = sorted(values[:half])
    right_values = sorted(values[half:])
    allocations = sorted(range(max(0, 10 - len(right_values)), min(10, half) + 1),
                         key=lambda count: (abs(count - 5), count))
    checked = 0
    for left_count in allocations:
        check_cancelled()
        right_count = 10 - left_count
        minimum = sum(left_values[:left_count]) + sum(right_values[:right_count])
        maximum = (sum(left_values[len(left_values) - left_count:])
                   + sum(right_values[len(right_values) - right_count:]))
        if maximum < wanted_total - radius or minimum > wanted_total + radius:
            continue

        # Keep only the current allocation's table in memory, rather than all
        # 0..10-item tables at once. Include the empty subset for 0+10 and 10+0.
        right = []
        for counter, indices in enumerate(itertools.combinations(range(half, len(sample)), right_count)):
            if counter % 1024 == 0:
                check_cancelled()
            right.append((sum(values[i] for i in indices), indices))
        right.sort(key=lambda entry: entry[0])
        sums = [entry[0] for entry in right]
        for counter, left in enumerate(itertools.combinations(range(half), left_count)):
            if counter % 256 == 0:
                check_cancelled()
            wanted = wanted_total - sum(values[i] for i in left)
            start = bisect.bisect_left(sums, wanted - radius)
            end = bisect.bisect_right(sums, wanted + radius)
            for offset, index in enumerate(range(start, end)):
                if offset % 64 == 0:
                    check_cancelled()
                indices = left + right[index][1]
                if combination_validator is not None and not combination_validator(indices):
                    continue
                result = calculate_output_float((sample[i].item for i in indices), ranges)
                checked += 1
                if target <= result < upper_bound:
                    return indices, result, checked
        del right, sums
    return None, 0.0, checked


def resolve_gc_inventory(items: list[dict[str, Any]], database: SkinRangeDatabase) -> list[ResolvedInput]:
    keys: dict[tuple[int, int], Any] = {}
    for skin in database.skins:
        if skin.def_index is not None and skin.paint_index is not None:
            keys.setdefault((skin.def_index, skin.paint_index), skin)
    entries = []
    for item in items:
        if item.get("trade_protected"):
            continue
        skin = keys.get((item.get("def_index"), item.get("paint_index")))
        if skin is None or not skin.can_trade_up:
            continue
        wear = item.get("wear")
        if not isinstance(wear, (int, float)) or not math.isfinite(wear):
            continue
        variant = "StatTrak™ " if item.get("stattrak") else "纪念品 " if item.get("quality") == 12 else ""
        entries.append({"name": variant + skin.name, "wear": format_wear(wear, None), "asset_id": str(item["id"])})
    return resolve_inputs(entries, database)


def validate_live_target(
    database: SkinRangeDatabase, *, target_skin_value: str,
    target_float_value: object, precision_value: object,
) -> tuple[SkinRecord, float, float, float, WearRanges]:
    """Reject impossible target intervals before reading inventory or sampling."""
    target = database.skin(target_skin_value)
    if target is not None and not database.can_produce(target):
        raise ValueError(database.contract_hint(target.name, outputs=True) or "该皮肤不能通过标准 10 合 1 产出")
    if target is None or target.rarity_rank is None or target.rarity_rank < 1:
        raise ValueError("请选择可以由下一品质汰换得到的目标皮肤")
    if skin_variant(target_skin_value) == TRACKED and not target.stattrak:
        raise ValueError("该目标皮肤没有 StatTrak™ 计数器版本")
    try:
        desired = float(target_float_value)
        precision = float(precision_value)
    except (TypeError, ValueError) as exc:
        raise ValueError("期望磨损和精度必须是有效数字") from exc
    if not math.isfinite(desired) or not target.minimum <= desired <= target.maximum:
        raise ValueError("期望磨损不在目标皮肤范围内")
    if not math.isfinite(precision) or precision <= 0:
        raise ValueError("精度必须大于 0")
    desired_decimal = Decimal(str(target_float_value))
    precision_decimal = Decimal(str(precision_value))
    with localcontext() as context:
        highest_place = max(desired_decimal.adjusted(), precision_decimal.adjusted())
        lowest_place = min(desired_decimal.as_tuple().exponent, precision_decimal.as_tuple().exponent)
        context.prec = max(50, highest_place - lowest_place + 2)
        upper = desired_decimal + precision_decimal
    ranges = parse_wear_ranges(0, 1, target.minimum, target.maximum)
    if not output_interval_is_reachable(desired_decimal, upper, ranges):
        raise TargetIntervalUnreachable("目标区间没有可接受的磨损值")
    # Round the exclusive bound upward so that result < upper_bound is exact
    # for representable results, even when conversion would round down to one.
    upper_bound = float(upper)
    if Decimal.from_float(upper_bound) < upper:
        upper_bound = math.nextafter(upper_bound, math.inf)
    return target, float32_ceiling(desired_decimal), upper_bound, precision, ranges


def search_live(
    inputs: list[ResolvedInput], database: SkinRangeDatabase, *, target_skin_value: str,
    target_float_value: object, precision_value: object, max_groups: int | None = None,
    target_variant: str | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    target, target_float, upper_bound, precision, ranges = validate_live_target(
        database, target_skin_value=target_skin_value,
        target_float_value=target_float_value, precision_value=precision_value,
    )
    # Older callers supplying only a catalog ID search both classes separately.
    if skin_variant(target_skin_value) == TRACKED:
        target_variant = TRACKED
    if target_variant not in (None, "普通", TRACKED):
        raise ValueError("请选择普通或 StatTrak™ 计数器目标")
    if target_variant == TRACKED and not target.stattrak:
        raise ValueError("该目标皮肤没有 StatTrak™ 计数器版本")
    threshold = (target_float - target.minimum) / (target.maximum - target.minimum)
    eligible = [
        value for value in inputs
        if value.skin.rarity_rank == target.rarity_rank - 1
        and value.skin.can_trade_up
        and target.id in value.skin.outcome_ids
        and (target_variant is None or _contract_class(value.variant) == _contract_class(target_variant))
    ]
    by_class: dict[str, list[ResolvedInput]] = defaultdict(list)
    for value in eligible:
        by_class[_contract_class(value.variant)].append(value)
    if not any(len(values) >= 10 for values in by_class.values()):
        if target_variant:
            label = "普通（含纪念品）" if target_variant == "普通" else TRACKED
            raise NoMatchingCombination(f"符合目标的{label}材料有 {len(eligible)} 件，还缺 {10 - len(eligible)} 件。")
        normal = len(by_class.get("normal", ()))
        stattrak = len(by_class.get("stattrak", ()))
        raise NoMatchingCombination(
            f"当前仓库只有 {len(eligible)} 件符合目标的下级饰品。"
            f"普通（含纪念品）{normal} 件，还缺 {10 - normal} 件；"
            f"StatTrak™ {stattrak} 件，还缺 {10 - stattrak} 件。"
            "两类不能混用，任一类凑齐 10 件即可搜索。"
        )
    rng = random.SystemRandom()
    groups = []
    candidates_checked = 0
    for values in by_class.values():
        remaining = list(values)
        while len(remaining) >= 10 and (max_groups is None or len(groups) < max_groups):
            if should_stop and should_stop():
                raise SearchCancelled("计算已停止")
            below = [v for v in remaining if (v.item.value - v.skin.minimum) / (v.skin.maximum - v.skin.minimum) < threshold]
            above = [v for v in remaining if v not in below]
            selected = None
            match = None
            attempts = 0
            for attempts in range(1, 6):
                sample = rng.sample(below, min(20, len(below))) + rng.sample(above, min(20, len(above)))
                if len(sample) < 10:
                    break
                rng.shuffle(sample)
                indices, found_float, checked = _sample_combo(
                    sample, target_float, upper_bound, ranges, should_stop,
                )
                candidates_checked += checked
                if indices:
                    selected = [sample[i] for i in indices]
                    match = found_float
                    break
            if selected is None or match is None:
                break
            contract = calculate_contract(selected, database)
            groups.append({
                "group_number": len(groups) + 1, "result_float": match,
                "difference": match - target_float, "window_used": len(sample), "window_start": 1,
                "attempts": attempts,
                "items": [{"position": v.position, "original_position": v.position,
                           "name": v.skin.name, "wear": v.wear_text, "rarity": v.skin.rarity_name,
                           "asset_id": v.asset_id, "rarity_rank": v.skin.rarity_rank,
                           "variant": v.variant} for v in selected],
                "possible_outcomes": contract["outcomes"],
            })
            used = {v.asset_id for v in selected}
            remaining = [v for v in remaining if v.asset_id not in used]
        if max_groups is not None and len(groups) >= max_groups:
            break
    if not groups:
        raise NoMatchingCombination("本轮抽样未找到目标组合，可重新搜索、放宽精度或增加该目标的下级库存")
    return {"target_skin": target.public_dict(target_variant or "普通"), "target_float": target_float,
            "precision": precision, "position_scheme": "gc_inventory", "groups": groups,
            "group_count": len(groups), "remaining_count": len(eligible) - len(groups) * 10,
            "input_count": len(inputs), "included_count": len(eligible), "excluded_count": len(inputs) - len(eligible),
            "stop_reason": "已完成本轮抽样搜索（每组最多 5 次，样本内覆盖全部十件组合）", "candidates_checked": candidates_checked}
