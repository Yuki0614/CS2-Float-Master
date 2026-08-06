"""各独立命令共用的 config.py 加载与路径解析。"""

from __future__ import annotations

import importlib
from pathlib import Path
from types import ModuleType
from typing import Iterable


PROJECT_DIR = Path(__file__).resolve().parent.parent


def load_settings(required_names: Iterable[str]) -> ModuleType:
    """加载 config.py，并仅检查调用模块真正需要的配置项。"""

    settings = importlib.import_module("config")
    missing = [name for name in required_names if not hasattr(settings, name)]
    if missing:
        raise ValueError("config.py 缺少配置: " + ", ".join(missing))
    return settings


def config_path(value: str) -> Path:
    """相对路径以项目目录为基准，因此可以从任意工作目录运行脚本。"""

    path = Path(value)
    return path if path.is_absolute() else PROJECT_DIR / path
