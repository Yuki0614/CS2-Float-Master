"""本机 Node 进程与 CS2 Game Coordinator 的隔离连接。"""

from __future__ import annotations

import atexit
import json
import os
import secrets
import subprocess
from threading import Lock
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .app_config import PROJECT_DIR
from .steam_token_store import load_vault, save_vault


BRIDGE_DIR = PROJECT_DIR / "gc_bridge"


class GCBridge:
    def __init__(self) -> None:
        self._lock = Lock()
        self._process: subprocess.Popen[str] | None = None
        self._port = 0
        self._secret = ""
        self._vault = load_vault()
        self._active_key = str(self._vault.get("selected") or "")
        self._remember_active = bool(self._active_key)
        atexit.register(self.close)

    def _start(self) -> None:
        if self._process is not None and self._process.poll() is None:
            return
        if not (BRIDGE_DIR / "node_modules" / "globaloffensive").is_dir():
            raise ValueError("GC 组件未安装：请在 gc_bridge 目录运行 npm install")
        self._secret = secrets.token_urlsafe(32)
        environment = os.environ.copy()
        environment["FLOAT_GC_SECRET"] = self._secret
        try:
            self._process = subprocess.Popen(
                [str(BRIDGE_DIR / "node.exe") if (BRIDGE_DIR / "node.exe").is_file() else "node", str(BRIDGE_DIR / "bridge.js")],
                cwd=BRIDGE_DIR,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as exc:
            raise ValueError(f"无法启动 Node GC 组件：{exc}") from exc
        assert self._process.stdout is not None
        ready = self._process.stdout.readline().strip()
        if not ready.startswith("READY "):
            self.close()
            raise ValueError("GC 组件启动失败；请检查 Node.js 和 npm 依赖")
        try:
            self._port = int(ready.split()[1])
        except (IndexError, ValueError) as exc:
            self.close()
            raise ValueError("GC 组件未返回有效端口") from exc
        saved = self._vault["accounts"].get(self._active_key)
        if saved and saved.get("refresh_token"):
            try:
                self._send("/resume", {
                    "refresh_token": saved["refresh_token"],
                    "account_name": saved.get("label", ""),
                })
            except ValueError:
                pass

    def _send(self, path: str, payload: dict | None = None) -> dict:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        request = Request(
            f"http://127.0.0.1:{self._port}{path}",
            data=body,
            headers={
                "Content-Type": "application/json",
                "X-Float-GC-Secret": self._secret,
            },
            method="POST" if body is not None else "GET",
        )
        try:
            timeout = 600 if path in {"/execute", "/organize"} else 180 if path in {"/inventory", "/inventory-diagnosis", "/verify", "/lookup", "/organize-preview"} else 40
            with urlopen(request, timeout=timeout) as response:
                return json.load(response)
        except HTTPError as exc:
            try:
                error = json.load(exc)
            except (ValueError, OSError):
                error = {}
            raise ValueError(str(error.get("error") or "GC 请求失败")) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise ValueError(f"无法连接本机 GC 组件：{exc}") from exc

    def _sync_token(self, status: dict) -> None:
        value = str(self._send("/session-token").get("refresh_token") or "")
        if not self._remember_active or not self._active_key:
            return
        accounts = self._vault["accounts"]
        previous = accounts.get(self._active_key, {})
        token = value or previous.get("refresh_token", "")
        if not token:
            return
        record = {
            "label": status.get("account_name") or previous.get("label") or self._active_key,
            "steam_id": status.get("steam_id") or previous.get("steam_id") or "",
            "refresh_token": token,
        }
        if record != previous or self._vault.get("selected") != self._active_key:
            accounts[self._active_key] = record
            self._vault["selected"] = self._active_key
            try:
                save_vault(self._vault)
            except OSError as exc:
                raise ValueError(f"无法加密保存 Steam 登录状态：{exc}") from exc

    def _public_accounts(self) -> list[dict]:
        return [
            {"key": key, "label": value.get("label") or key, "steam_id": value.get("steam_id") or ""}
            for key, value in self._vault["accounts"].items()
        ]

    def request(self, path: str, payload: dict | None = None) -> dict:
        with self._lock:
            self._start()
            if path == "/login":
                account_name = str((payload or {}).get("account_name") or "").strip()
                if not account_name:
                    raise ValueError("请输入 Steam 账号")
                result = self._send(path, payload)
                self._active_key = account_name.casefold()
                self._remember_active = bool((payload or {}).get("remember"))
                if not self._remember_active and self._active_key in self._vault["accounts"]:
                    self._vault["accounts"].pop(self._active_key)
                    if self._vault.get("selected") == self._active_key:
                        self._vault["selected"] = ""
                    save_vault(self._vault)
            elif path == "/switch":
                key = str((payload or {}).get("key") or "")
                saved = self._vault["accounts"].get(key)
                if not saved:
                    raise ValueError("没有保存该 Steam 账号")
                result = self._send("/resume", {
                    "refresh_token": saved["refresh_token"],
                    "account_name": saved.get("label", ""),
                })
                self._active_key = key
                self._remember_active = True
                self._vault["selected"] = key
                save_vault(self._vault)
            else:
                result = self._send(path, payload)
            if path == "/logout":
                self._vault["accounts"].pop(self._active_key, None)
                self._vault["selected"] = ""
                save_vault(self._vault)
                self._active_key = ""
                self._remember_active = False
            if path in {"/status", "/login", "/guard", "/switch"}:
                self._sync_token(result)
            result["accounts"] = self._public_accounts()
            result["active_key"] = self._active_key
            return result

    def close(self) -> None:
        if self._process is not None and self._process.poll() is None:
            self._process.terminate()
        self._process = None
        self._port = 0
        self._secret = ""
