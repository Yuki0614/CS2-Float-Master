"""加载本地 CS2 皮肤、收藏品、武器箱与 10 合 1 关系数据。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from .app_config import PROJECT_DIR


DEFAULT_DATABASE_PATH = PROJECT_DIR / "data" / "database" / "skin_wear_ranges.json"
EXTERIOR_SUFFIX = re.compile(
    r"\s*[\(（](?:"
    r"崭新出厂|略有磨损|久经沙场|破损不堪|战痕累累|"
    r"Factory New|Minimal Wear|Field-Tested|Well-Worn|Battle-Scarred"
    r")[\)）]\s*$",
    re.IGNORECASE,
)
# Steam uses a prefix, while BUFF also inserts the variant after the weapon.
TRACKED = "StatTrak™"
_TRACKED_MARK = r"(?:StatTrak(?:™)?|计数器|暗金|(?<![a-z])ST(?![a-z]))"
_SOUVENIR_MARK = r"(?:纪念品|Souvenir)"
TRACKED_MARK = re.compile(rf"[（(]\s*{_TRACKED_MARK}\s*[）)]|{_TRACKED_MARK}", re.IGNORECASE)
SOUVENIR_MARK = re.compile(rf"[（(]\s*{_SOUVENIR_MARK}\s*[）)]|{_SOUVENIR_MARK}", re.IGNORECASE)
WEAPON_NAME_ALIASES = {
    "加利尔 AR": "加利尔AR",
    "格洛克 18 型": "格洛克18型",
    "USP 消音版": "USP消音版",
    "M4A1 消音版": "M4A1消音版",
}


@dataclass(frozen=True)
class SkinWearRange:
    canonical_name: str
    minimum: float
    maximum: float


@dataclass(frozen=True)
class SkinRecord:
    id: str
    name: str
    weapon: str
    category: str
    rarity_id: str
    rarity_name: str
    rarity_color: str
    rarity_rank: Optional[int]
    minimum: float
    maximum: float
    image: str
    collection_ids: tuple[str, ...]
    crate_ids: tuple[str, ...]
    can_trade_up: bool
    outcome_ids: tuple[str, ...]
    def_index: Optional[int] = None
    paint_index: Optional[int] = None
    stattrak: bool = False

    def display_name(self, variant: str) -> str:
        return f"{variant} {self.name}" if variant in (TRACKED, "纪念品") else self.name

    def public_dict(self, variant: str = "普通") -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.display_name(variant),
            "weapon": self.weapon,
            "category": self.category,
            "rarity": {
                "id": self.rarity_id,
                "name": self.rarity_name,
                "color": self.rarity_color,
                "rank": self.rarity_rank,
            },
            "min": self.minimum,
            "max": self.maximum,
            "image": self.image,
            "collection_ids": list(self.collection_ids),
            "crate_ids": list(self.crate_ids),
            "can_trade_up": self.can_trade_up,
            "outcome_ids": list(self.outcome_ids),
        }


def skin_variant(name: str) -> str:
    if TRACKED_MARK.search(name):
        if SOUVENIR_MARK.search(name):
            raise ValueError("计数器和纪念品不能同时选择")
        return TRACKED
    return "纪念品" if SOUVENIR_MARK.search(name) else "普通"


def normalize_skin_name(name: str) -> str:
    normalized = SOUVENIR_MARK.sub("", TRACKED_MARK.sub("", str(name))).strip()
    normalized = EXTERIOR_SUFFIX.sub("", normalized)
    normalized = " ".join(normalized.split())
    weapon_name, separator, finish_name = normalized.partition("|")
    if separator:
        weapon_name = WEAPON_NAME_ALIASES.get(weapon_name.strip(), weapon_name.strip())
        normalized = f"{weapon_name} | {finish_name.strip()}"
    return normalized


class SkinRangeDatabase:
    def __init__(self, path: Path = DEFAULT_DATABASE_PATH) -> None:
        self.path = Path(path)
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise ValueError(
                f"缺少皮肤数据库 {self.path.name}；请先运行 scripts/update_database.ps1"
            ) from exc
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"无法读取皮肤数据库: {exc}") from exc

        raw_ranges = payload.get("ranges")
        if not isinstance(raw_ranges, dict) or not raw_ranges:
            raise ValueError("皮肤数据库格式不正确")

        self.payload = payload
        self.updated_utc = str(payload.get("updated_utc") or "")
        self.schema_version = int(payload.get("schema_version") or 1)
        self._ranges: dict[str, SkinWearRange] = {}
        for name, values in raw_ranges.items():
            if not isinstance(values, dict):
                continue
            canonical_name = normalize_skin_name(name)
            wear_range = SkinWearRange(
                canonical_name=str(name),
                minimum=float(values["min"]),
                maximum=float(values["max"]),
            )
            self._ranges[canonical_name.casefold()] = wear_range

        self._skins_by_id: dict[str, SkinRecord] = {}
        self._skins_by_name: dict[str, list[SkinRecord]] = {}
        gc_keys_path = self.path.with_name("gc_skin_keys.json")
        try:
            gc_keys = json.loads(gc_keys_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            gc_keys = {}
        if not isinstance(gc_keys, dict):
            raise ValueError("GC 皮肤编号数据库格式不正确")
        raw_skins = payload.get("skins")
        if isinstance(raw_skins, list):
            for value in raw_skins:
                if not isinstance(value, dict) or not value.get("id") or not value.get("name"):
                    continue
                rarity = value.get("rarity") if isinstance(value.get("rarity"), dict) else {}
                rank_value = rarity.get("rank")
                gc_key = gc_keys.get(str(value["id"]), {})
                if not isinstance(gc_key, dict):
                    gc_key = {}
                record = SkinRecord(
                    id=str(value["id"]),
                    name=str(value["name"]),
                    weapon=str(value.get("weapon") or ""),
                    category=str(value.get("category") or ""),
                    rarity_id=str(rarity.get("id") or ""),
                    rarity_name=str(rarity.get("name") or "未知品质"),
                    rarity_color=str(rarity.get("color") or "#8b93a7"),
                    rarity_rank=int(rank_value) if rank_value is not None else None,
                    minimum=float(value["min"]),
                    maximum=float(value["max"]),
                    image=str(value.get("image") or ""),
                    collection_ids=tuple(str(item) for item in value.get("collection_ids", [])),
                    crate_ids=tuple(str(item) for item in value.get("crate_ids", [])),
                    can_trade_up=bool(value.get("can_trade_up")),
                    stattrak=bool(value.get("stattrak")),
                    outcome_ids=tuple(str(item) for item in value.get("outcome_ids", [])),
                    def_index=int(gc_key["def_index"]) if gc_key.get("def_index") else None,
                    paint_index=int(gc_key["paint_index"]) if gc_key.get("paint_index") else None,
                )
                self._skins_by_id[record.id] = record
                key = normalize_skin_name(record.name).casefold()
                self._skins_by_name.setdefault(key, []).append(record)

        self.collections = tuple(
            item for item in payload.get("collections", []) if isinstance(item, dict)
        )
        self.cases = tuple(item for item in payload.get("cases", []) if isinstance(item, dict))
        self._collections_by_id = {
            str(item["id"]): item for item in self.collections if item.get("id")
        }
        self._cases_by_id = {str(item["id"]): item for item in self.cases if item.get("id")}

    @property
    def has_catalog(self) -> bool:
        return bool(self._skins_by_id and self.collections)

    @property
    def skins(self) -> tuple[SkinRecord, ...]:
        return tuple(self._skins_by_id.values())

    def lookup(self, name: str) -> Optional[SkinWearRange]:
        return self._ranges.get(normalize_skin_name(name).casefold())

    def require(self, name: str) -> SkinWearRange:
        result = self.lookup(name)
        if result is None:
            raise ValueError(
                f"皮肤数据库中找不到“{name}”；请检查名称或运行 scripts/update_database.ps1"
            )
        return result

    def skin(self, identifier_or_name: str) -> Optional[SkinRecord]:
        direct = self._skins_by_id.get(str(identifier_or_name))
        if direct is not None:
            return direct
        matches = self._skins_by_name.get(normalize_skin_name(identifier_or_name).casefold(), [])
        return matches[0] if matches else None

    def require_skin(self, identifier_or_name: str) -> SkinRecord:
        result = self.skin(identifier_or_name)
        if result is None:
            raise ValueError(f"皮肤数据库中找不到“{identifier_or_name}”")
        return result

    def search_skins(self, query: str = "", limit: int | None = 30) -> list[SkinRecord]:
        query_key = normalize_skin_name(query).casefold()
        values = list(self._skins_by_id.values())
        if query_key:
            values = [skin for skin in values if query_key in skin.name.casefold()]
            values.sort(
                key=lambda skin: (
                    not skin.name.casefold().startswith(query_key),
                    len(skin.name),
                    skin.name,
                )
            )
        return values if limit is None else values[: max(1, min(int(limit), 200))]

    def contract_suggestions(self, query: str, *, outputs: bool, limit: int) -> list[dict[str, Any]]:
        """Keep the catalog ID and selected variant separate for trade-up searches."""
        requested = skin_variant(query)
        normalized = normalize_skin_name(query).casefold()
        words = normalized.replace("|", " ").replace("-", "").split()
        if (not words and requested == "普通") or (outputs and requested == "纪念品"):
            return []
        eligible = {sid for s in self.skins if s.can_trade_up for sid in s.outcome_ids} if outputs else set()
        matches = []
        for skin in self.skins:
            if (outputs and skin.id not in eligible) or (not outputs and not skin.can_trade_up):
                continue
            key = skin.name.casefold().replace("-", "").replace(" | ", "").replace(" ", "")
            if all(word in key for word in words):
                matches.append(skin)
        matches.sort(key=lambda s: (s.name.casefold() != normalized, not s.name.casefold().startswith(normalized),
                                    len(s.name), s.name))
        variants = [requested] if requested != "普通" else ["普通", TRACKED]
        suggestions = []
        for skin in matches:
            for variant in variants:
                if variant == TRACKED and not skin.stattrak:
                    continue
                suggestions.append({**skin.public_dict(variant), "variant": variant})
                if len(suggestions) >= limit:
                    return suggestions
        return suggestions

    def collection(self, collection_id: str) -> Optional[dict[str, Any]]:
        return self._collections_by_id.get(str(collection_id))

    def case(self, case_id: str) -> Optional[dict[str, Any]]:
        return self._cases_by_id.get(str(case_id))

    def skins_for_ids(self, skin_ids: list[str] | tuple[str, ...]) -> list[SkinRecord]:
        return [self._skins_by_id[skin_id] for skin_id in skin_ids if skin_id in self._skins_by_id]

    def __len__(self) -> int:
        return len(self._ranges)
