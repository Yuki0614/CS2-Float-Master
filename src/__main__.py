"""支持通过 ``python -m src`` 启动本地 WebUI。"""

from .web_server import main


if __name__ == "__main__":
    raise SystemExit(main())
