"""从带表头的“名称<Tab>磨损”列表中提取并筛选饰品。"""

from __future__ import annotations

import argparse
import math
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Dict, List, Optional, Sequence, Tuple

from .app_config import config_path, load_settings
from .skin_range_db import SkinRangeDatabase
from .wear_list_io import WearListEntry, write_wear_entries


EXTRACTOR_CONFIG = (
    "INPUT_FILES",
    "ORIGINAL_LIST_FILE",
    "REMAINING_LIST_FILE",
    "EXCLUDED_WEAR_PREFIXES",
)

NUMBER_PATTERN = re.compile(
    r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
)


@dataclass(frozen=True)
class WearOccurrence:
    name: str
    token: str


@dataclass(frozen=True)
class ExtractionSummary:
    count: int
    extracted_count: int
    input_paths: Tuple[Path, ...]
    file_counts: Tuple[int, ...]
    original_path: Path
    remaining_path: Path
    tokens: Tuple[str, ...]
    excluded_tokens: Tuple[str, ...]
    excluded_items: Tuple[WearOccurrence, ...]
    excluded_name_keywords: Tuple[str, ...]


@dataclass(frozen=True)
class SkinInventorySummary:
    count: int
    skin_counts: Tuple[Tuple[str, int], ...]
    input_paths: Tuple[Path, ...]

    @property
    def skin_type_count(self) -> int:
        return len(self.skin_counts)


def extract_wears(
    page_text: str,
    excluded_prefixes: Sequence[str] = (),
    excluded_name_keywords: Sequence[str] = (),
) -> List[str]:
    """提取磨损，并应用磨损前缀和名称关键词过滤。"""

    occurrences = _extract_occurrences(page_text, "传入的名称磨损列表")
    occurrences, _ = _exclude_occurrences(
        occurrences,
        excluded_prefixes,
        excluded_name_keywords,
    )
    return [occurrence.token for occurrence in occurrences]


def _extract_occurrences(page_text: str, source: str) -> List[WearOccurrence]:
    """严格读取带表头的两列表格。"""

    lines = page_text.splitlines()
    first_content_index = next(
        (index for index, line in enumerate(lines) if line.strip()),
        None,
    )
    if first_content_index is None:
        raise ValueError(f"{source} 是空文件")

    first_fields = [part.strip() for part in lines[first_content_index].split("\t")]
    if first_fields != ["名称", "磨损"]:
        raise ValueError(
            f"{source} 的第一行必须是“名称<Tab>磨损”表头"
        )

    occurrences: List[WearOccurrence] = []
    for line_number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        if line_number == first_content_index + 1:
            continue

        fields = line.split("\t")
        if len(fields) != 2:
            raise ValueError(
                f"{source} 第 {line_number} 行不是“名称<Tab>磨损”格式"
            )

        name = fields[0].strip()
        token = fields[1].strip()
        if not name or NUMBER_PATTERN.fullmatch(token) is None:
            raise ValueError(
                f"{source} 第 {line_number} 行的名称或磨损格式不正确"
            )

        parsed = float(token)
        if not math.isfinite(parsed) or not 0.0 <= parsed <= 1.0:
            raise ValueError(
                f"{source} 第 {line_number} 行的磨损不在 0 到 1 之间: {token}"
            )
        occurrences.append(
            WearOccurrence(
                name=name,
                token=token,
            )
        )

    if not occurrences:
        raise ValueError(f"{source} 的表头后没有饰品记录")
    return occurrences


def _normalize_excluded_prefixes(prefixes: Sequence[str]) -> Tuple[str, ...]:
    """验证过滤前缀；空前缀会误删全部磨损，因此不允许。"""

    normalized: List[str] = []
    for value in prefixes:
        prefix = str(value).strip()
        if not prefix:
            raise ValueError("EXCLUDED_WEAR_PREFIXES 不能包含空前缀")
        normalized.append(prefix)
    return tuple(normalized)


def _normalize_excluded_name_keywords(
    keywords: Sequence[str],
) -> Tuple[str, ...]:
    """名称关键词按包含关系匹配；空白项直接忽略。"""

    return tuple(
        keyword
        for value in keywords
        if (keyword := str(value).strip())
    )


def _exclude_occurrences(
    occurrences: Sequence[WearOccurrence],
    excluded_prefixes: Sequence[str],
    excluded_name_keywords: Sequence[str] = (),
) -> Tuple[List[WearOccurrence], List[WearOccurrence]]:
    """按磨损前缀或名称关键词过滤。"""

    prefixes = _normalize_excluded_prefixes(excluded_prefixes)
    keywords = _normalize_excluded_name_keywords(excluded_name_keywords)
    folded_keywords = tuple(keyword.casefold() for keyword in keywords)
    kept: List[WearOccurrence] = []
    excluded: List[WearOccurrence] = []
    for occurrence in occurrences:
        folded_name = occurrence.name.casefold()
        excluded_by_name = bool(
            any(keyword in folded_name for keyword in folded_keywords)
        )
        destination = (
            excluded
            if (
                any(occurrence.token.startswith(prefix) for prefix in prefixes)
                or excluded_by_name
            )
            else kept
        )
        destination.append(occurrence)
    return kept, excluded


def read_page_text(path: Path) -> str:
    """输入文件统一使用 UTF-8，可带 BOM。"""

    return path.read_text(encoding="utf-8-sig")


def extract_file(
    input_path: Path,
    original_path: Path,
    remaining_path: Path,
    excluded_prefixes: Sequence[str] = (),
    excluded_name_keywords: Sequence[str] = (),
) -> ExtractionSummary:
    """提取一个名称和磨损列表文件。"""

    return extract_files(
        (input_path,),
        original_path,
        remaining_path,
        excluded_prefixes,
        excluded_name_keywords,
    )


def extract_files(
    input_paths: Sequence[Path],
    original_path: Path,
    remaining_path: Path,
    excluded_prefixes: Sequence[str] = (),
    excluded_name_keywords: Sequence[str] = (),
) -> ExtractionSummary:
    """合并输入列表，再按磨损前缀和名称过滤。"""

    paths = tuple(Path(path) for path in input_paths)
    if not paths:
        raise ValueError("至少需要提供一个名称和磨损列表文件")

    all_occurrences: List[WearOccurrence] = []
    file_counts: List[int] = []
    for path in paths:
        occurrences = _extract_occurrences(read_page_text(path), str(path))
        all_occurrences.extend(occurrences)
        file_counts.append(len(occurrences))

    kept_occurrences, excluded_occurrences = _exclude_occurrences(
        all_occurrences,
        excluded_prefixes,
        excluded_name_keywords,
    )

    # 先完成所有文件的读取和过滤，再写文件，保证格式错误不会污染现有列表。
    tokens = [occurrence.token for occurrence in kept_occurrences]

    work_entries = tuple(
        WearListEntry(name=occurrence.name, token=occurrence.token)
        for occurrence in kept_occurrences
    )
    write_wear_entries(original_path, work_entries)
    write_wear_entries(remaining_path, work_entries)
    return ExtractionSummary(
        count=len(tokens),
        extracted_count=len(all_occurrences),
        input_paths=paths,
        file_counts=tuple(file_counts),
        original_path=original_path,
        remaining_path=remaining_path,
        tokens=tuple(tokens),
        excluded_tokens=tuple(
            occurrence.token for occurrence in excluded_occurrences
        ),
        excluded_items=tuple(excluded_occurrences),
        excluded_name_keywords=_normalize_excluded_name_keywords(
            excluded_name_keywords
        ),
    )


def inspect_files(input_paths: Sequence[Path]) -> SkinInventorySummary:
    """只读取输入列表并按首次出现顺序统计皮肤名称，不写任何文件。"""

    paths = tuple(Path(path) for path in input_paths)
    if not paths:
        raise ValueError("至少需要提供一个名称和磨损列表文件")

    occurrences: List[WearOccurrence] = []
    for path in paths:
        current = _extract_occurrences(read_page_text(path), str(path))
        occurrences.extend(current)

    skin_counts: Dict[str, int] = {}
    for occurrence in occurrences:
        skin_counts[occurrence.name] = skin_counts.get(occurrence.name, 0) + 1

    return SkinInventorySummary(
        count=len(occurrences),
        skin_counts=tuple(skin_counts.items()),
        input_paths=paths,
    )


def _announce_inventory(summary: SkinInventorySummary) -> None:
    print(f"皮肤总数: {summary.count}")
    database = SkinRangeDatabase()
    print(f"皮肤种类: {summary.skin_type_count}")
    for index, (name, count) in enumerate(summary.skin_counts, 1):
        skin_range = database.lookup(name)
        range_text = (
            f"；磨损区间 {skin_range.minimum:g}～{skin_range.maximum:g}"
            if skin_range is not None
            else "；数据库未找到"
        )
        print(f"  {index}. {name}：{count} 件{range_text}")


def _configured_input_paths(settings: ModuleType) -> Tuple[Path, ...]:
    """从 config.py 的 INPUT_FILES 读取一个或多个 UTF-8 列表。"""

    configured = settings.INPUT_FILES
    if isinstance(configured, (str, Path)):
        raise ValueError("config.py 中的 INPUT_FILES 必须是文件路径列表")
    values = tuple(configured)
    if not values:
        raise ValueError("config.py 中的 INPUT_FILES 不能为空")
    return tuple(config_path(str(value)) for value in values)


def inspect_from_config(
    settings: Optional[ModuleType] = None,
    announce: bool = True,
) -> SkinInventorySummary:
    """预览配置中的输入列表，供询问名称排除项之前展示。"""

    if settings is None:
        settings = load_settings(EXTRACTOR_CONFIG)
    summary = inspect_files(_configured_input_paths(settings))
    if announce:
        _announce_inventory(summary)
    return summary


def _announce(summary: ExtractionSummary) -> None:
    print(
        f"已从 {len(summary.input_paths)} 个输入列表识别 "
        f"{summary.extracted_count} 个磨损。"
    )
    for path, count in zip(summary.input_paths, summary.file_counts):
        print(f"  {path.name}: {count} 个")
    if summary.excluded_tokens:
        print(f"已剔除 {len(summary.excluded_tokens)} 个磨损：")
        for occurrence in summary.excluded_items:
            print(f"  {occurrence.name}: {occurrence.token}")
    print(f"剩余 {summary.count} 个磨损参与组合计算。")
    print(f"完整列表: {summary.original_path}")
    print(f"工作列表: {summary.remaining_path}")


def run_from_config(
    settings: Optional[ModuleType] = None,
    announce: bool = True,
    excluded_name_keywords: Sequence[str] = (),
) -> ExtractionSummary:
    """使用 config.py 运行提取；可供独立入口或总流程调用。"""

    if settings is None:
        settings = load_settings(EXTRACTOR_CONFIG)
    summary = extract_files(
        _configured_input_paths(settings),
        config_path(settings.ORIGINAL_LIST_FILE),
        config_path(settings.REMAINING_LIST_FILE),
        settings.EXCLUDED_WEAR_PREFIXES,
        excluded_name_keywords,
    )
    if announce:
        _announce(summary)
    return summary


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "input_files",
        nargs="*",
        help="可选：直接提供一个或多个名称磨损列表；省略时读取 config.py",
    )
    parser.add_argument(
        "--exclude-names",
        default="",
        help="按名称包含关系剔除；多个关键词用空格分隔",
    )
    parser.add_argument(
        "--inspect-only",
        action="store_true",
        help="只显示皮肤总数、种类和名称，不写磨损列表",
    )
    args = parser.parse_args(argv)
    try:
        if args.inspect_only:
            if args.input_files:
                summary = inspect_files(
                    tuple(Path(value).resolve() for value in args.input_files)
                )
                _announce_inventory(summary)
            else:
                inspect_from_config()
            return 0

        excluded_name_keywords = tuple(args.exclude_names.split())
        if args.input_files:
            settings = load_settings(EXTRACTOR_CONFIG)
            summary = extract_files(
                tuple(Path(value).resolve() for value in args.input_files),
                config_path(settings.ORIGINAL_LIST_FILE),
                config_path(settings.REMAINING_LIST_FILE),
                settings.EXCLUDED_WEAR_PREFIXES,
                excluded_name_keywords,
            )
            _announce(summary)
        else:
            run_from_config(excluded_name_keywords=excluded_name_keywords)
        return 0
    except (OSError, ValueError) as exc:
        print(f"提取失败: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
