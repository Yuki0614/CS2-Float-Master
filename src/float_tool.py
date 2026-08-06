"""一键入口：先提取名称和磨损列表，再运行独立计算模块。"""

from __future__ import annotations

import argparse
import sys
from typing import Optional, Sequence

from .app_config import load_settings
from .float_calculator import (
    CALCULATOR_CONFIG,
    prompt_calculation_parameters,
    run_from_config as run_calculation,
)
from .wear_extractor import (
    EXTRACTOR_CONFIG,
    inspect_from_config,
    run_from_config as run_extraction,
)


ALL_CONFIG = tuple(dict.fromkeys(EXTRACTOR_CONFIG + CALCULATOR_CONFIG))


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--extract-only", action="store_true", help="只提取磨损，不搜索组合"
    )
    parser.add_argument(
        "--exclude-names",
        help="按名称包含关系剔除；多个关键词用空格分隔",
    )
    args = parser.parse_args(argv)

    try:
        settings = load_settings(EXTRACTOR_CONFIG if args.extract_only else ALL_CONFIG)
        exclude_names = args.exclude_names
        inspect_from_config(settings=settings, announce=True)
        if exclude_names is None:
            exclude_names = input(
                "输入要剔除的名称关键词，多个用空格隔开；无需剔除直接回车: "
            ).strip()
        run_extraction(
            settings=settings,
            announce=True,
            excluded_name_keywords=tuple((exclude_names or "").split()),
        )
        if not args.extract_only:
            parameters = prompt_calculation_parameters()
            run_calculation(
                settings=settings,
                announce=True,
                requested_target=parameters[0],
                precision=parameters[1],
                output_min=parameters[2],
                output_max=parameters[3],
            )
        return 0
    except (OSError, ValueError, OverflowError) as exc:
        print(f"运行失败: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
