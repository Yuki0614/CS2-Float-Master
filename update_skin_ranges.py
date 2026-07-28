"""从简体中文 CS2 皮肤数据生成本地磨损区间数据库。"""

from __future__ import annotations

import json
import sys
import urllib.request
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path


SOURCE_URL = (
    "https://raw.githubusercontent.com/ByMykel/CSGO-API/"
    "main/public/api/zh-CN/skins.json"
)
OUTPUT_PATH = Path(__file__).with_name("skin_wear_ranges.json")


def _decimal_text(value: object) -> str:
    try:
        decimal_value = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"无法识别磨损区间数值: {value!r}") from exc
    if not decimal_value.is_finite() or not Decimal(0) <= decimal_value <= Decimal(1):
        raise ValueError(f"磨损区间必须位于 0 到 1: {value!r}")
    return format(decimal_value, "f")


def build_database(items: object) -> dict:
    if not isinstance(items, list):
        raise ValueError("上游 skins.json 不是数组")

    ranges: dict[str, dict[str, str]] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        minimum = item.get("min_float")
        maximum = item.get("max_float")
        if not name or minimum is None or maximum is None:
            continue

        current = {
            "min": _decimal_text(minimum),
            "max": _decimal_text(maximum),
        }
        if Decimal(current["max"]) <= Decimal(current["min"]):
            continue

        previous = ranges.get(name)
        if previous is not None and previous != current:
            raise ValueError(
                f"同一中文名称出现不同磨损区间: {name}: {previous} / {current}"
            )
        ranges[name] = current

    if len(ranges) < 1000:
        raise ValueError(f"只生成了 {len(ranges)} 条区间，拒绝覆盖现有数据库")

    return {
        "schema_version": 1,
        "source": SOURCE_URL,
        "updated_utc": datetime.now(timezone.utc).isoformat(),
        "skin_count": len(ranges),
        "ranges": dict(sorted(ranges.items())),
    }


def main() -> int:
    request = urllib.request.Request(
        SOURCE_URL,
        headers={"User-Agent": "CS2-Float-Calculator/1.0"},
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            items = json.load(response)
        database = build_database(items)
        OUTPUT_PATH.write_text(
            json.dumps(database, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(f"已更新 {database['skin_count']} 种皮肤磨损区间: {OUTPUT_PATH}")
        return 0
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"更新失败: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
