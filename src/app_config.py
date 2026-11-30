"""源码和便携版共用的项目目录及 config.py 加载。"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Iterable


PROJECT_DIR = (
    Path(sys.executable).resolve().parent if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parent.parent
)


def load_settings(required_names: Iterable[str]) -> ModuleType:
    """加载 config.py，并仅检查调用模块真正需要的配置项。"""

    config_file = PROJECT_DIR / "config.py"
    spec = importlib.util.spec_from_file_location("floatlab_config", config_file)
    if spec is None or spec.loader is None:
        raise ValueError(f"无法加载配置文件: {config_file}")
    settings = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(settings)
    missing = [name for name in required_names if not hasattr(settings, name)]
    if missing:
        raise ValueError("config.py 缺少配置: " + ", ".join(missing))
    return settings


def config_path(value: str) -> Path:
    """相对路径以项目目录为基准，因此可以从任意工作目录运行脚本。"""

    path = Path(value)
    return path if path.is_absolute() else PROJECT_DIR / path
