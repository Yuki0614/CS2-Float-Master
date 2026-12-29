"""WebUI 使用的标准 10 合 1 校验、概率与磨损计算。"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Optional, Sequence

from .float_calculator import (
    WearItem,
    SearchCancelled,
    calculate_output_float,
    find_combo,
    float32,
    float32_ceiling,
    format_wear,
    parse_wear_ranges,
)
from .skin_range_db import TRACKED, SkinRangeDatabase, SkinRecord, skin_variant


SPECIAL_SEARCH_WINDOW_SIZE = 30
SPECIAL_SEARCH_WINDOW_STEP = 5
SPECIAL_SEARCH_MAX_WINDOW_SIZE = 50
SPECIAL_SEARCH_ROLL_STEP = 20


@dataclass(frozen=True)
class ResolvedInput:
    position: int
    entered_name: str
    wear_text: str
    skin: SkinRecord
    item: WearItem
    variant: str
    asset_id: str = ""


def exterior_name(value: float) -> str:
    if value < 0.07:
        return "崭新出厂"
    if value < 0.15:
        return "略有磨损"
    if value < 0.38:
        return "久经沙场"
    if value < 0.45:
        return "破损不堪"
    return "战痕累累"


def _contract_class(variant: str) -> str:
    """纪念品自 2026-05 起可与普通品质混合；StatTrak™ 仍独立。"""

    return "stattrak" if variant == "StatTrak™" else "normal"


def resolve_inputs(
    entries: Iterable[dict[str, Any]], database: SkinRangeDatabase
) -> list[ResolvedInput]:
    resolved: list[ResolvedInput] = []
    for position, entry in enumerate(entries, 1):
        if not isinstance(entry, dict):
            raise ValueError(f"第 {position} 件输入格式不正确")
        name = str(entry.get("name") or "").strip()
        wear_text = str(entry.get("wear") or "").strip()
        if not name or not wear_text:
            raise ValueError(f"第 {position} 件皮肤的名称和磨损不能为空")
        skin = database.skin(name)
        if skin is None:
            raise ValueError(f"第 {position} 件皮肤“{name}”不在数据库中")
        variant = skin_variant(name)
        if variant == TRACKED and not skin.stattrak:
            raise ValueError(f"第 {position} 件皮肤“{skin.name}”没有 StatTrak™ 计数器版本")
        try:
            wear = float(wear_text)
        except ValueError as exc:
            raise ValueError(f"第 {position} 件皮肤的磨损不是有效数字") from exc
        if not math.isfinite(wear) or not 0 <= wear <= 1:
            raise ValueError(f"第 {position} 件皮肤的磨损必须位于 0 到 1")
        if wear < skin.minimum - 1e-8 or wear > skin.maximum + 1e-8:
            raise ValueError(
                f"第 {position} 件“{skin.name}”的磨损 {wear_text} 超出"
                f" {skin.minimum:g}～{skin.maximum:g}"
            )
        resolved.append(
            ResolvedInput(
                position=position,
                entered_name=name,
                wear_text=wear_text,
                skin=skin,
                item=WearItem(
                    text=wear_text,
                    value=float32(wear),
                    name=skin.name,
                    input_min=float32(skin.minimum),
                    input_max=float32(skin.maximum),
                ),
                variant=variant,
                asset_id=str(entry.get("asset_id") or "").strip(),
            )
        )
    return resolved


def parse_inventory_text(text: str) -> list[dict[str, str]]:
    lines = [line for line in str(text).splitlines() if line.strip()]
    if not lines:
        raise ValueError("请先粘贴“名称<Tab>磨损”列表")
    first = [part.strip() for part in lines[0].split("\t")]
    if first in (["名称", "磨损"], ["名称", "磨损", "物品ID"]):
        lines = lines[1:]
    entries: list[dict[str, str]] = []
    for line_number, line in enumerate(lines, 1):
        fields = line.split("\t")
        if len(fields) not in (2, 3) or not fields[0].strip() or not fields[1].strip():
            raise ValueError(
                f"列表第 {line_number} 行格式错误，应为“皮肤名称<Tab>磨损<Tab>物品ID”"
            )
        asset_id = fields[2].strip() if len(fields) == 3 else ""
        if asset_id and not asset_id.isdecimal():
            raise ValueError(f"列表第 {line_number} 行的物品ID必须是数字")
        entries.append({"name": fields[0].strip(), "wear": fields[1].strip(), "asset_id": asset_id})
    if not entries:
        raise ValueError("列表中没有皮肤记录")
    return entries


def exclude_inventory_entries(
    entries: Sequence[dict[str, str]], excluded_name_keywords: Sequence[str]
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Split inventory by case-insensitive name substrings, matching the legacy CLI."""

    keywords = tuple(
        keyword.casefold()
        for value in excluded_name_keywords
        if (keyword := str(value).strip())
    )
    if not keywords:
        return list(entries), []
    kept: list[dict[str, str]] = []
    excluded: list[dict[str, str]] = []
    for entry in entries:
        name = str(entry.get("name") or "").casefold()
        destination = excluded if any(keyword in name for keyword in keywords) else kept
        destination.append(entry)
    return kept, excluded


def _collection_outcomes(
    database: SkinRangeDatabase, collection_id: str, input_rank: int
) -> list[SkinRecord]:
    collection = database.collection(collection_id)
    if collection is None:
        return []
    return [
        skin
        for skin in database.skins_for_ids(collection.get("skin_ids", []))
        if skin.rarity_rank == input_rank + 1
    ]


def validate_contract(inputs: Sequence[ResolvedInput]) -> tuple[int, str]:
    if len(inputs) != 10:
        raise ValueError(f"指定 10 合 1 必须恰好输入 10 件皮肤，当前为 {len(inputs)} 件")
    ranks = {value.skin.rarity_rank for value in inputs}
    if None in ranks or len(ranks) != 1:
        names = "、".join(sorted({value.skin.rarity_name for value in inputs}))
        raise ValueError(f"10 件皮肤必须为同一品质，当前包含：{names}")
    contract_classes = {_contract_class(value.variant) for value in inputs}
    if len(contract_classes) != 1:
        raise ValueError("StatTrak™ 皮肤不能与普通或纪念品皮肤混在同一份合成合同中")
    unavailable = [value.skin.name for value in inputs if not value.skin.can_trade_up]
    if unavailable:
        preview = "、".join(dict.fromkeys(unavailable))
        raise ValueError(f"以下皮肤在所属收藏品中没有下一品质产物，不能用于 10 合 1：{preview}")
    if "stattrak" in contract_classes:
        output_variant = "StatTrak™"
    elif any(value.variant == "纪念品" for value in inputs):
        output_variant = "普通（纪念品属性移除）"
    else:
        output_variant = "普通"
    return int(next(iter(ranks))), output_variant


def calculate_contract(
    inputs: Sequence[ResolvedInput], database: SkinRangeDatabase
) -> dict[str, Any]:
    input_rank, variant = validate_contract(inputs)
    probabilities: dict[str, float] = defaultdict(float)
    contributing_collections: dict[str, set[str]] = defaultdict(set)

    for value in inputs:
        eligible: list[tuple[str, list[SkinRecord]]] = []
        for collection_id in value.skin.collection_ids:
            outcomes = _collection_outcomes(database, collection_id, input_rank)
            if outcomes:
                eligible.append((collection_id, outcomes))
        if not eligible:
            raise ValueError(f"皮肤“{value.skin.name}”缺少可用的下一品质收藏品数据")
        collection_weight = 1.0 / len(inputs) / len(eligible)
        for collection_id, outcomes in eligible:
            outcome_weight = collection_weight / len(outcomes)
            for skin in outcomes:
                probabilities[skin.id] += outcome_weight
                contributing_collections[skin.id].add(collection_id)

    outcomes: list[dict[str, Any]] = []
    wear_items = [value.item for value in inputs]
    for skin_id, probability in probabilities.items():
        skin = database.require_skin(skin_id)
        ranges = parse_wear_ranges(0, 1, skin.minimum, skin.maximum)
        output_float = calculate_output_float(wear_items, ranges)
        outcomes.append(
            {
                "skin": skin.public_dict(variant),
                "probability": probability,
                "percent": probability * 100,
                "wear": output_float,
                "wear_text": format_wear(output_float),
                "exterior": exterior_name(output_float),
                "collection_ids": sorted(contributing_collections[skin_id]),
            }
        )
    outcomes.sort(key=lambda value: (-value["probability"], value["skin"]["name"]))
    return {
        "input_rarity": inputs[0].skin.rarity_name,
        "output_rarity": outcomes[0]["skin"]["rarity"]["name"] if outcomes else "",
        "variant": variant,
        "outcomes": outcomes,
        "probability_total": sum(probabilities.values()),
    }


def search_special(
    inputs: Sequence[ResolvedInput],
    database: SkinRangeDatabase,
    target_float_value: object,
    precision_value: object,
    target_skin_value: Optional[str] = None,
    output_min_value: Optional[object] = None,
    output_max_value: Optional[object] = None,
    max_groups: Optional[int] = None,
    rolling_window: bool = False,
    should_stop: Optional[Callable[[], bool]] = None,
) -> dict[str, Any]:
    if len(inputs) < 10:
        raise ValueError(f"特殊磨损搜索至少需要 10 件皮肤，当前为 {len(inputs)} 件")
    if max_groups is not None and max_groups < 1:
        raise ValueError("组合数量上限必须至少为 1")
    if should_stop is not None and should_stop():
        raise SearchCancelled("计算已停止")
    try:
        precision = float(precision_value)
    except (TypeError, ValueError) as exc:
        raise ValueError("精度必须是有效数字") from exc
    if not math.isfinite(precision) or precision <= 0:
        raise ValueError("精度必须是大于 0 的有限数值")
    target_float = float32_ceiling(target_float_value)

    target_variant = skin_variant(target_skin_value or "")
    target_skin = database.skin(target_skin_value or "") if target_skin_value else None
    if target_skin_value and target_skin is None:
        raise ValueError(f"目标皮肤“{target_skin_value}”不在数据库中")
    if target_skin is not None:
        output_min = target_skin.minimum
        output_max = target_skin.maximum
        if not output_min <= target_float <= output_max:
            raise ValueError(
                f"目标磨损不在“{target_skin.name}”的 {output_min:g}～{output_max:g} 区间内"
            )
        if target_skin.rarity_rank is None or target_skin.rarity_rank <= 0:
            raise ValueError(f"目标皮肤“{target_skin.name}”没有可用于 10 合 1 的上一品质")
    else:
        if output_min_value in (None, "") or output_max_value in (None, ""):
            raise ValueError("未选择目标皮肤时，必须手动填写目标皮肤磨损下限和上限")
        ranges = parse_wear_ranges(0, 1, output_min_value, output_max_value)
        output_min, output_max = ranges.output_min, ranges.output_max
        if not output_min <= target_float <= output_max:
            raise ValueError("目标磨损必须位于手动填写的磨损范围内")

    def build_candidate_groups(values_to_group: Sequence[ResolvedInput]) -> list[list[ResolvedInput]]:
        grouped: dict[tuple[Optional[int], str], list[ResolvedInput]] = defaultdict(list)
        for value in values_to_group:
            if value.skin.can_trade_up:
                grouped[(value.skin.rarity_rank, _contract_class(value.variant))].append(value)

        candidate_groups: list[list[ResolvedInput]] = []
        for (rank, variant_name), values in grouped.items():
            if target_variant == TRACKED and variant_name != "stattrak":
                continue
            if rank is None or len(values) < 10:
                continue
            if target_skin is not None:
                if rank + 1 != target_skin.rarity_rank:
                    continue
                compatible = [value for value in values if target_skin.id in value.skin.outcome_ids]
                if not compatible:
                    continue
                compatible_positions = {value.position for value in compatible}
                values = compatible + [value for value in values if value.position not in compatible_positions]
            candidate_groups.append(values)
        return candidate_groups

    candidate_groups = build_candidate_groups(inputs)

    if not candidate_groups:
        if target_skin is not None:
            raise ValueError(
                f"给出的库存无法合成“{target_skin.name}”：需要至少一件同收藏品、"
                "同为目标上一品质的皮肤，并凑齐 10 件同品质合同"
            )
        raise ValueError("给出的库存中没有至少 10 件同品质且存在下一品质产物的皮肤")

    ranges = parse_wear_ranges(0, 1, output_min, output_max)
    upper_bound = float(target_float_value) + precision
    remaining = list(inputs)
    matches: list[dict[str, Any]] = []
    searched = 0
    searched_inventory = 0

    # Keep the legacy CLI behaviour: remove each hit before searching again.
    while len(remaining) >= 10:
        if should_stop is not None and should_stop():
            raise SearchCancelled("计算已停止")
        current_positions = {
            value.position: index
            for index, value in enumerate(remaining, start=1)
        }
        candidate_groups = build_candidate_groups(remaining)
        if not candidate_groups:
            break
        selected: Optional[list[ResolvedInput]] = None
        match = None
        matched_window_size = 0
        matched_window_start = 0
        for values in candidate_groups:
            window_starts = range(0, len(values), SPECIAL_SEARCH_ROLL_STEP) if rolling_window else (0,)
            for window_start in window_starts:
                if should_stop is not None and should_stop():
                    raise SearchCancelled("计算已停止")
                available = len(values) - window_start
                if available < 10:
                    break
                window_limit = min(available, SPECIAL_SEARCH_MAX_WINDOW_SIZE)
                initial_window_size = (
                    SPECIAL_SEARCH_WINDOW_SIZE
                    if window_start == 0
                    else SPECIAL_SEARCH_WINDOW_SIZE + SPECIAL_SEARCH_WINDOW_STEP
                )
                window_size = min(initial_window_size, window_limit)
                while True:
                    window = values[window_start : window_start + window_size]

                    def validator(indices: tuple[int, ...]) -> bool:
                        if target_skin is None:
                            return True
                        return any(
                            target_skin.id in window[index].skin.outcome_ids
                            for index in indices
                        )

                    outcome = find_combo(
                        [value.item for value in window],
                        target=target_float,
                        precision=precision,
                        combo_size=10,
                        upper_bound=upper_bound,
                        wear_ranges=ranges,
                        combination_validator=validator,
                        should_stop=should_stop,
                    )
                    searched += outcome.candidates_checked
                    searched_inventory += len(window)
                    if outcome.match is not None:
                        selected = [window[index] for index in outcome.match.indices]
                        match = outcome.match
                        matched_window_size = window_size
                        matched_window_start = window_start + 1
                        break
                    if window_size >= window_limit:
                        break
                    window_size = min(
                        window_size + SPECIAL_SEARCH_WINDOW_STEP,
                        window_limit,
                    )
                if selected is not None:
                    break
            if selected is not None:
                break

        if selected is None or match is None:
            break

        contract = calculate_contract(selected, database)
        matches.append(
            {
                "group_number": len(matches) + 1,
                "result_float": match.result_float,
                "difference": match.difference,
                "window_used": matched_window_size,
                "window_start": matched_window_start,
                "items": [
                    {
                        "position": current_positions[value.position],
                        "original_position": value.position,
                        "name": value.skin.name,
                        "wear": value.wear_text,
                        "rarity": value.skin.rarity_name,
                        "asset_id": value.asset_id,
                        "rarity_rank": value.skin.rarity_rank,
                        "variant": value.variant,
                    }
                    for value in selected
                ],
                "possible_outcomes": contract["outcomes"],
            }
        )
        selected_positions = {value.position for value in selected}
        remaining = [value for value in remaining if value.position not in selected_positions]
        if max_groups is not None and len(matches) >= max_groups:
            break

    if not matches:
        raise ValueError(
            f"没有找到落在 [{format_wear(target_float)}, {format_wear(upper_bound)}) 的有效 10 件组合；"
            "可适当放宽精度或补充库存"
        )

    if max_groups is not None and len(matches) >= max_groups:
        stop_reason = f"已找到 {len(matches)} 组有效合成组合，按要求停止搜索"
    else:
        stop_reason = "剩余库存不足 10 件" if len(remaining) < 10 else "剩余库存中没有符合目标区间的有效组合"
    return {
        "target_skin": target_skin.public_dict(target_variant) if target_skin else None,
        "target_float": target_float,
        "precision": precision,
        "position_scheme": "remaining_inventory",
        "groups": matches,
        "group_count": len(matches),
        "remaining_count": len(remaining),
        "stop_reason": stop_reason,
        "candidates_checked": searched,
        "searched_inventory": searched_inventory,
    }
