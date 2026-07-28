"""提取模块与计算模块之间的磨损列表文件格式。"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, List, Optional, Sequence


SEPARATOR_PATTERN = re.compile(r"[,\s]+")


@dataclass(frozen=True)
class WearListEntry:
    name: Optional[str]
    token: str


def validate_wear_token(token: str) -> str:
    """验证一个十进制磨损文本，但不改变它的显示精度。"""

    try:
        value = float(token)
    except ValueError as exc:
        raise ValueError(f"磨损列表中存在无法识别的内容: {token}") from exc
    if not math.isfinite(value) or not 0.0 <= value <= 1.0:
        raise ValueError(f"发现不合法的磨损值: {token}")
    return token


def parse_wear_list(text: str) -> List[str]:
    """读取带名称表格或旧的逗号、空格、换行分隔磨损值。"""

    return [entry.token for entry in parse_wear_entries(text)]


def parse_wear_entries(text: str) -> List[WearListEntry]:
    """读取稳定的“名称<Tab>磨损”工作列表，同时兼容旧纯数字列表。"""

    lines = text.splitlines()
    first_content = next((line for line in lines if line.strip()), None)
    if first_content is not None:
        header = [field.strip() for field in first_content.split("\t")]
        if len(header) >= 2 and header[0] == "名称" and header[-1] == "磨损":
            entries: List[WearListEntry] = []
            header_skipped = False
            for line_number, line in enumerate(lines, 1):
                if not line.strip():
                    continue
                if not header_skipped:
                    header_skipped = True
                    continue
                fields = line.rsplit("\t", 1)
                if len(fields) != 2 or not fields[0].strip():
                    raise ValueError(
                        f"磨损工作列表第 {line_number} 行不是“名称<Tab>磨损”格式"
                    )
                entries.append(
                    WearListEntry(
                        name=fields[0].strip(),
                        token=validate_wear_token(fields[1].strip()),
                    )
                )
            return entries

    tokens = [part for part in SEPARATOR_PATTERN.split(text.strip()) if part]
    return [
        WearListEntry(name=None, token=validate_wear_token(token))
        for token in tokens
    ]


def format_wear_list(tokens: Iterable[str]) -> str:
    """生成一行一个、逗号分隔的稳定中间格式。"""

    validated = [validate_wear_token(str(token)) for token in tokens]
    if not validated:
        return ""
    return ",\n".join(validated) + "\n"


def format_wear_entries(entries: Sequence[WearListEntry]) -> str:
    """有名称时保存 TSV；旧格式或空列表继续保存纯磨损。"""

    values = tuple(entries)
    if not values:
        return ""
    named = [entry.name is not None for entry in values]
    if all(named):
        lines = ["名称\t磨损"]
        for entry in values:
            name = str(entry.name).strip()
            if not name or "\t" in name or "\n" in name or "\r" in name:
                raise ValueError(f"皮肤名称无法写入工作列表: {entry.name!r}")
            lines.append(f"{name}\t{validate_wear_token(entry.token)}")
        return "\n".join(lines) + "\n"
    if any(named):
        raise ValueError("不能在同一个磨损工作列表中混合有名称和无名称的记录")
    return format_wear_list(entry.token for entry in values)


def read_wear_entries(path: Path) -> List[WearListEntry]:
    return parse_wear_entries(path.read_text(encoding="utf-8-sig"))


def write_wear_entries(path: Path, entries: Sequence[WearListEntry]) -> None:
    path.write_text(format_wear_entries(entries), encoding="utf-8")
