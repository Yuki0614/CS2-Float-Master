"""从 CSGO-API 生成 WebUI 与合成计算共用的本地 CS2 数据库。"""

from __future__ import annotations

import json
import sys
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any


API_ROOT = (
    "https://raw.githubusercontent.com/ByMykel/CSGO-API/"
    "main/public/api/zh-CN"
)
SOURCE_URLS = {
    "skins": f"{API_ROOT}/skins.json",
    "collections": f"{API_ROOT}/collections.json",
    "crates": f"{API_ROOT}/crates.json",
}
if getattr(sys, "frozen", False):
    from src.app_config import PROJECT_DIR
else:
    PROJECT_DIR = Path(__file__).resolve().parent.parent
OUTPUT_PATH = PROJECT_DIR / "data" / "database" / "skin_wear_ranges.json"
GC_KEYS_PATH = PROJECT_DIR / "data" / "database" / "gc_skin_keys.json"

RARITY_ORDER = (
    "rarity_common_weapon",
    "rarity_uncommon_weapon",
    "rarity_rare_weapon",
    "rarity_mythical_weapon",
    "rarity_legendary_weapon",
    "rarity_ancient_weapon",
)
RARITY_RANK = {rarity_id: rank for rank, rarity_id in enumerate(RARITY_ORDER)}


def _decimal_text(value: object) -> str:
    try:
        decimal_value = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"无法识别磨损区间数值: {value!r}") from exc
    if not decimal_value.is_finite() or not Decimal(0) <= decimal_value <= Decimal(1):
        raise ValueError(f"磨损区间必须位于 0 到 1: {value!r}")
    return format(decimal_value, "f")


def _brief_rarity(value: object) -> dict[str, Any]:
    rarity = value if isinstance(value, dict) else {}
    rarity_id = str(rarity.get("id") or "")
    return {
        "id": rarity_id,
        "name": str(rarity.get("name") or "未知品质"),
        "color": str(rarity.get("color") or "#8b93a7"),
        "rank": RARITY_RANK.get(rarity_id),
    }


def _id_list(values: object) -> list[str]:
    if not isinstance(values, list):
        return []
    return [
        str(value["id"])
        for value in values
        if isinstance(value, dict) and value.get("id")
    ]


def build_database(
    skin_items: object,
    collection_items: object,
    crate_items: object,
) -> dict[str, Any]:
    """合并三个上游数组，并预计算每件皮肤的标准 10 合 1 产物。"""

    if not all(isinstance(value, list) for value in (skin_items, collection_items, crate_items)):
        raise ValueError("上游 skins/collections/crates 数据必须都是数组")

    raw_skins = {
        str(item.get("id")): item
        for item in skin_items
        if isinstance(item, dict) and item.get("id")
    }
    collection_skin_ids: dict[str, list[str]] = {}
    collection_by_id: dict[str, dict[str, Any]] = {}
    for item in collection_items:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        collection_id = str(item["id"])
        ids = [skin_id for skin_id in _id_list(item.get("contains")) if skin_id in raw_skins]
        collection_skin_ids[collection_id] = ids
        collection_by_id[collection_id] = item

    # skins.json 中的 collections 字段和 collections.json 的 contains 应当一致；
    # 两者取并集可兼容上游短暂的生成次序差异。
    skin_collections: dict[str, set[str]] = defaultdict(set)
    for skin_id, item in raw_skins.items():
        skin_collections[skin_id].update(_id_list(item.get("collections")))
    for collection_id, skin_ids in collection_skin_ids.items():
        for skin_id in skin_ids:
            skin_collections[skin_id].add(collection_id)

    outcomes_by_skin: dict[str, set[str]] = defaultdict(set)
    for collection_id, skin_ids in collection_skin_ids.items():
        by_rank: dict[int, list[str]] = defaultdict(list)
        for skin_id in skin_ids:
            rarity_id = str((raw_skins[skin_id].get("rarity") or {}).get("id") or "")
            rank = RARITY_RANK.get(rarity_id)
            if rank is not None:
                by_rank[rank].append(skin_id)
        for rank, ids in by_rank.items():
            next_ids = by_rank.get(rank + 1, [])
            if not next_ids:
                continue
            for skin_id in ids:
                outcomes_by_skin[skin_id].update(next_ids)

    ranges: dict[str, dict[str, str]] = {}
    skins: list[dict[str, Any]] = []
    for skin_id, item in raw_skins.items():
        name = str(item.get("name") or "").strip()
        minimum = item.get("min_float")
        maximum = item.get("max_float")
        if not name or minimum is None or maximum is None:
            continue
        minimum_text = _decimal_text(minimum)
        maximum_text = _decimal_text(maximum)
        if Decimal(maximum_text) <= Decimal(minimum_text):
            continue

        current_range = {"min": minimum_text, "max": maximum_text}
        previous = ranges.get(name)
        if previous is not None and previous != current_range:
            raise ValueError(f"同一中文名称出现不同磨损区间: {name}: {previous} / {current_range}")
        ranges[name] = current_range

        weapon = item.get("weapon") if isinstance(item.get("weapon"), dict) else {}
        category = item.get("category") if isinstance(item.get("category"), dict) else {}
        rarity = _brief_rarity(item.get("rarity"))
        collection_ids = sorted(
            collection_id
            for collection_id in skin_collections.get(skin_id, set())
            if collection_id in collection_by_id
        )
        outcome_ids = sorted(outcomes_by_skin.get(skin_id, set()))
        skins.append(
            {
                "id": skin_id,
                "name": name,
                "weapon": str(weapon.get("name") or ""),
                "category": str(category.get("name") or ""),
                "rarity": rarity,
                "min": minimum_text,
                "max": maximum_text,
                "image": str(item.get("image") or ""),
                "collection_ids": collection_ids,
                "crate_ids": sorted(_id_list(item.get("crates"))),
                "can_trade_up": bool(outcome_ids),
                "stattrak": bool(item.get("stattrak")),
                "outcome_ids": outcome_ids,
            }
        )

    skins.sort(key=lambda skin: (str(skin["weapon"]), str(skin["name"]), str(skin["id"])))
    skin_by_id = {skin["id"]: skin for skin in skins}

    collections: list[dict[str, Any]] = []
    for collection_id, item in collection_by_id.items():
        skin_ids = [skin_id for skin_id in collection_skin_ids[collection_id] if skin_id in skin_by_id]
        if not skin_ids:
            continue
        rarity_counts = Counter(skin_by_id[skin_id]["rarity"]["id"] for skin_id in skin_ids)
        collections.append(
            {
                "id": collection_id,
                "name": str(item.get("name") or collection_id),
                "release_date": item.get("release_date"),
                "image": str(item.get("image") or ""),
                "crate_ids": sorted(_id_list(item.get("crates"))),
                "skin_ids": skin_ids,
                "rarity_counts": dict(rarity_counts),
            }
        )
    collections.sort(key=lambda value: str(value["name"]))

    cases: list[dict[str, Any]] = []
    for item in crate_items:
        if not isinstance(item, dict) or item.get("type") != "Case" or not item.get("id"):
            continue
        case_id = str(item["id"])
        skin_ids = [skin_id for skin_id in _id_list(item.get("contains")) if skin_id in skin_by_id]
        if not skin_ids:
            continue
        linked_collections = sorted(
            collection["id"]
            for collection in collections
            if case_id in collection["crate_ids"]
        )
        cases.append(
            {
                "id": case_id,
                "name": str(item.get("name") or case_id),
                "first_sale_date": item.get("first_sale_date"),
                "image": str(item.get("image") or ""),
                "collection_ids": linked_collections,
                "skin_ids": skin_ids,
                "rare_item_ids": _id_list(item.get("contains_rare")),
            }
        )
    cases.sort(key=lambda value: str(value["name"]))

    if len(ranges) < 1000 or len(collections) < 40 or len(cases) < 20:
        raise ValueError(
            f"生成数据量异常（皮肤 {len(ranges)}、收藏品 {len(collections)}、武器箱 {len(cases)}），拒绝覆盖"
        )

    rarity_labels: dict[str, dict[str, Any]] = {}
    for skin in skins:
        rarity = skin["rarity"]
        if rarity["id"] in RARITY_RANK:
            rarity_labels[rarity["id"]] = rarity

    return {
        "schema_version": 2,
        "sources": SOURCE_URLS,
        "updated_utc": datetime.now(timezone.utc).isoformat(),
        "skin_count": len(ranges),
        "skin_variant_count": len(skins),
        "collection_count": len(collections),
        "case_count": len(cases),
        "rarity_order": [rarity_labels.get(rarity_id, {"id": rarity_id, "rank": rank}) for rank, rarity_id in enumerate(RARITY_ORDER)],
        "ranges": dict(sorted(ranges.items())),
        "skins": skins,
        "collections": collections,
        "cases": cases,
    }


def build_gc_keys(skin_items: object) -> dict[str, dict[str, int]]:
    """Preserve the GC weapon and paint identifiers for inventory matching."""
    if not isinstance(skin_items, list):
        raise ValueError("上游 skins 数据必须是数组")
    keys = {}
    for item in skin_items:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        weapon = item.get("weapon") if isinstance(item.get("weapon"), dict) else {}
        try:
            def_index = int(weapon.get("weapon_id"))
            paint_index = int(item.get("paint_index"))
        except (TypeError, ValueError):
            continue
        if def_index > 0 and paint_index > 0:
            keys[str(item["id"])] = {"def_index": def_index, "paint_index": paint_index}
    return dict(sorted(keys.items()))


def _download(url: str) -> Any:
    request = urllib.request.Request(url, headers={"User-Agent": "CS2-Float-WebUI/2.0"})
    with urllib.request.urlopen(request, timeout=90) as response:
        return json.load(response)


def main() -> int:
    try:
        payloads = {name: _download(url) for name, url in SOURCE_URLS.items()}
        database = build_database(payloads["skins"], payloads["collections"], payloads["crates"])
        OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
        OUTPUT_PATH.write_text(
            json.dumps(database, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        GC_KEYS_PATH.write_text(
            json.dumps(build_gc_keys(payloads["skins"]), ensure_ascii=False, separators=(",", ":")) + "\n",
            encoding="utf-8",
        )
        print(
            "数据库更新完成："
            f"{database['skin_count']} 种皮肤，"
            f"{database['collection_count']} 个收藏品，"
            f"{database['case_count']} 个武器箱。\n{OUTPUT_PATH}"
        )
        return 0
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"更新失败: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
