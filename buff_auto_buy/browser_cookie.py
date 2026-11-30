"""Capture a BUFF session from a dedicated, visible local Edge login window."""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path
from urllib.request import urlopen

from src.app_config import PROJECT_DIR


def edge_executable() -> Path:
    for variable in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA"):
        directory = os.environ.get(variable)
        if directory:
            executable = Path(directory) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if executable.is_file():
                return executable
    raise ValueError("未找到 Microsoft Edge，请手动粘贴并保存 BUFF Cookie。")


def _valid_edge_port(port: int) -> bool:
    if not 1 <= port <= 65535:
        return False
    try:
        with urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1) as response:
            payload = json.load(response)
        return str(payload.get("Browser") or "").startswith("Edg/") and bool(payload.get("webSocketDebuggerUrl"))
    except (OSError, ValueError, TypeError):
        return False


def _profile_debugging_port(profile: Path) -> int | None:
    """Find the local CDP port if Edge relaunched and removed its discovery file."""

    if os.name != "nt":
        return None
    script = (
        "$ids = @(Get-CimInstance Win32_Process -Filter \"name = 'msedge.exe'\" | "
        "Where-Object { $_.CommandLine -like ('*' + $env:FLOATLAB_BROWSER_PROFILE + '*') -and "
        "$_.CommandLine -notlike '*--type=*' } | Select-Object -ExpandProperty ProcessId); "
        "Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | "
        "Where-Object { $_.OwningProcess -in $ids -and $_.LocalAddress -eq '127.0.0.1' } | "
        "Select-Object -ExpandProperty LocalPort"
    )
    environment = dict(os.environ, FLOATLAB_BROWSER_PROFILE=str(profile))
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, timeout=5, env=environment,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode:
        return None
    for line in result.stdout.splitlines():
        if line.strip().isdigit():
            port = int(line.strip())
            if _valid_edge_port(port):
                return port
    return None


def _active_debugging_port(profile: Path) -> int | None:
    active_port = profile / "DevToolsActivePort"
    if active_port.is_file():
        try:
            first_line = active_port.read_text(encoding="utf-8").splitlines()[0]
            if first_line.isdigit() and _valid_edge_port(int(first_line)):
                return int(first_line)
        except (OSError, IndexError):
            pass
    return _profile_debugging_port(profile)


def _browser_profile() -> Path:
    profile = PROJECT_DIR / "data" / "private" / "BUFFBrowser"
    profile.mkdir(parents=True, exist_ok=True)
    return profile


def _launch_edge(profile: Path) -> subprocess.Popen:
    return subprocess.Popen([
        str(edge_executable()), f"--user-data-dir={profile}",
        "--remote-debugging-address=127.0.0.1", "--remote-debugging-port=0",
        "--no-first-run", "--new-window", "https://buff.163.com/",
    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _wait_for_debugging_port(profile: Path) -> int | None:
    deadline = time.monotonic() + 20
    next_process_scan = time.monotonic() + 2
    while time.monotonic() < deadline:
        active_port = profile / "DevToolsActivePort"
        port = _active_debugging_port(profile) if active_port.is_file() else None
        if port is None and time.monotonic() >= next_process_scan:
            port = _profile_debugging_port(profile)
            next_process_scan = time.monotonic() + 2
        if port is not None:
            return port
        time.sleep(0.2)
    return None


def open_buff_verification() -> None:
    """Keep the dedicated browser open for BUFF's own interactive verification."""

    profile = _browser_profile()
    _launch_edge(profile)
    if _wait_for_debugging_port(profile) is None:
        raise ValueError("专用 Edge 窗口没有开放连接；请关闭该专用窗口后重试。")


def capture_buff_cookie(timeout_seconds: int = 180) -> str:
    """Open a separate Edge profile and read only BUFF cookies through its own CDP port."""

    bundled_node = PROJECT_DIR / "gc_bridge" / "node.exe"
    node = str(bundled_node) if bundled_node.is_file() else "node"
    helper = PROJECT_DIR / "buff_auto_buy" / "cookie_capture.js"
    if not helper.is_file():
        raise ValueError("客户端缺少浏览器登录组件，请重新安装完整版或手动保存 Cookie。")
    profile = _browser_profile()
    process = _launch_edge(profile)
    port = _wait_for_debugging_port(profile)
    if port is None:
        if process.poll() is None:
            process.terminate()
        raise ValueError("无法启动专用 Edge 登录窗口，请手动保存 Cookie。")
    try:
        try:
            result = subprocess.run(
                [node, str(helper), str(port), str(timeout_seconds)],
                capture_output=True, text=True, timeout=timeout_seconds + 15,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        except FileNotFoundError as exc:
            raise ValueError("找不到 Node.js，请安装 Node.js 后重试。") from exc
        except subprocess.TimeoutExpired as exc:
            raise ValueError("等待 BUFF 登录超时，请重新点击获取 Cookie。") from exc
    finally:
        if process.poll() is None:
            process.terminate()
    if result.returncode:
        # stderr is intentionally not displayed; the helper must never leak cookies.
        raise ValueError("未能从专用 Edge 登录窗口获取 BUFF Cookie，请确认已完成登录后重试。")
    try:
        cookie = json.loads(result.stdout)["cookie"]
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise ValueError("浏览器没有返回有效 Cookie，请重新登录后重试。") from exc
    if not isinstance(cookie, str) or not cookie:
        raise ValueError("浏览器没有返回有效 Cookie，请重新登录后重试。")
    return cookie
