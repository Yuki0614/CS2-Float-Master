"""加载本地 CS2 皮肤磨损区间，并匹配简体中文市场名称。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


DEFAULT_DATABASE_PATH = Path(__file__).with_name("skin_wear_ranges.json")
EXTERIOR_SUFFIX = re.compile(
    r"\s*[\(（](?:"
    r"崭新出厂|略有磨损|久经沙场|破损不堪|战痕累累|"
    r"Factory New|Minimal Wear|Field-Tested|Well-Worn|Battle-Scarred"
    r")[\)）]\s*$",
    re.IGNORECASE,
)
QUALITY_PREFIX = re.compile(
    r"^\s*(?:(?:StatTrak™|StatTrak|纪念品|Souvenir)\s+)+",
    re.IGNORECASE,
)
WEAPON_NAME_ALIASES = {
    "加利尔 AR": "加利尔AR",
}


@dataclass(frozen=True)
class SkinWearRange:
    canonical_name: str
    minimum: float
    maximum: float


def normalize_skin_name(name: str) -> str:
    normalized = QUALITY_PREFIX.sub("", str(name).strip())
    normalized = EXTERIOR_SUFFIX.sub("", normalized)
    normalized = " ".join(normalized.split())
    weapon_name, separator, finish_name = normalized.partition("|")
    if separator:
        weapon_name = WEAPON_NAME_ALIASES.get(
            weapon_name.strip(),
            weapon_name.strip(),
        )
        normalized = f"{weapon_name} | {finish_name.strip()}"
    return normalized


class SkinRangeDatabase:
    def __init__(self, path: Path = DEFAULT_DATABASE_PATH) -> None:
        self.path = Path(path)
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise ValueError(
                f"缺少皮肤磨损数据库 {self.path.name}；"
                "请先运行 python update_skin_ranges.py"
            ) from exc
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"无法读取皮肤磨损数据库: {exc}") from exc

        raw_ranges = payload.get("ranges")
        if not isinstance(raw_ranges, dict) or not raw_ranges:
            raise ValueError("皮肤磨损数据库格式不正确")

        self.updated_utc = str(payload.get("updated_utc") or "")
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

    def lookup(self, name: str) -> Optional[SkinWearRange]:
        return self._ranges.get(normalize_skin_name(name).casefold())

    def require(self, name: str) -> SkinWearRange:
        result = self.lookup(name)
        if result is None:
            raise ValueError(
                f"皮肤磨损数据库中找不到“{name}”；"
                "请检查名称或运行 python update_skin_ranges.py 更新数据库"
            )
        return result

    def __len__(self) -> int:
        return len(self._ranges)
