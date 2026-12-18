"""SQLite 状态库：不保存明文 Cookie，不允许预算以失败重试为代价被绕过。"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from threading import RLock
from typing import Any

from .secure_cookie import protect, unprotect

RECIPE_JOURNAL = "buff_recipe_last_purchase"

# Windows 的精简 Python 发行版未必安装 IANA tzdata；预算只需固定按中国标准时间分日。
SHANGHAI = timezone(timedelta(hours=8), name="CST")


class Store:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._lock = RLock()
        self.connection = sqlite3.connect(path, check_same_thread=False)
        self.connection.row_factory = sqlite3.Row
        self.connection.executescript(
            """
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS secrets (key TEXT PRIMARY KEY, ciphertext BLOB NOT NULL);
            CREATE TABLE IF NOT EXISTS inventory_snapshots (
                steam_id TEXT PRIMARY KEY, item_count INTEGER NOT NULL, recorded_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS daily_spend (
                day TEXT PRIMARY KEY, reserved_cents INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS handled_orders (
                order_id TEXT PRIMARY KEY, status TEXT NOT NULL, created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT, created_at INTEGER NOT NULL, level TEXT NOT NULL, message TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS buff_recipe_history (
                id TEXT PRIMARY KEY, created_at INTEGER NOT NULL, purchase TEXT NOT NULL,
                craft_state TEXT NOT NULL DEFAULT 'ready', craft_result TEXT,
                deleted INTEGER NOT NULL DEFAULT 0
            );
            """
        )
        self.connection.commit()
        self._import_latest_recipe()

    def close(self) -> None:
        with self._lock:
            self.connection.close()

    @staticmethod
    def now() -> int:
        return int(datetime.now().timestamp())

    @staticmethod
    def day() -> str:
        return datetime.now(SHANGHAI).date().isoformat()

    def get_setting(self, key: str, default: Any) -> Any:
        with self._lock:
            row = self.connection.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            return default if row is None else json.loads(row["value"])

    def set_setting(self, key: str, value: Any) -> None:
        with self._lock, self.connection:
            self.connection.execute(
                "INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, json.dumps(value, ensure_ascii=False)),
            )

    def set_cookie(self, cookie: str) -> None:
        with self._lock, self.connection:
            self.connection.execute(
                "INSERT INTO secrets(key, ciphertext) VALUES ('buff_cookie', ?) ON CONFLICT(key) DO UPDATE SET ciphertext = excluded.ciphertext",
                (protect(cookie),),
            )

    def has_cookie(self) -> bool:
        with self._lock:
            return self.connection.execute("SELECT 1 FROM secrets WHERE key = 'buff_cookie'").fetchone() is not None

    def cookie(self) -> str:
        with self._lock:
            row = self.connection.execute("SELECT ciphertext FROM secrets WHERE key = 'buff_cookie'").fetchone()
            if row is None:
                raise ValueError("尚未保存 BUFF Cookie。")
            return unprotect(bytes(row["ciphertext"]))

    def delete_cookie(self) -> None:
        with self._lock, self.connection:
            self.connection.execute("DELETE FROM secrets WHERE key = 'buff_cookie'")

    def snapshot_inventory(self, steam_id: str, item_count: int) -> None:
        with self._lock, self.connection:
            self.connection.execute(
                "INSERT INTO inventory_snapshots(steam_id, item_count, recorded_at) VALUES (?, ?, ?) ON CONFLICT(steam_id) DO UPDATE SET item_count = excluded.item_count, recorded_at = excluded.recorded_at",
                (steam_id, item_count, self.now()),
            )

    def inventory(self, steam_id: str) -> dict[str, int] | None:
        with self._lock:
            row = self.connection.execute("SELECT item_count, recorded_at FROM inventory_snapshots WHERE steam_id = ?", (steam_id,)).fetchone()
            return None if row is None else {"item_count": row["item_count"], "recorded_at": row["recorded_at"]}

    def reserved_cents(self) -> int:
        with self._lock:
            row = self.connection.execute("SELECT reserved_cents FROM daily_spend WHERE day = ?", (self.day(),)).fetchone()
            return 0 if row is None else row["reserved_cents"]

    def reserve(self, amount_cents: int, limit_cents: int) -> bool:
        """同一 SQLite 事务中判定与预留，防止两个轮询任务同时超支。"""

        with self._lock, self.connection:
            current = self.reserved_cents()
            if current + amount_cents > limit_cents:
                return False
            self.connection.execute(
                "INSERT INTO daily_spend(day, reserved_cents) VALUES (?, ?) ON CONFLICT(day) DO UPDATE SET reserved_cents = excluded.reserved_cents",
                (self.day(), current + amount_cents),
            )
        return True

    def release(self, amount_cents: int) -> None:
        """仅释放本次尚未提交购买的预留金额。"""

        if amount_cents <= 0:
            return
        with self._lock, self.connection:
            current = self.reserved_cents()
            if amount_cents > current:
                raise ValueError("无法释放超过当前预留金额的预算。")
            self.connection.execute(
                "UPDATE daily_spend SET reserved_cents = ? WHERE day = ?",
                (current - amount_cents, self.day()),
            )

    def order_handled(self, order_id: str) -> bool:
        with self._lock:
            row = self.connection.execute("SELECT status FROM handled_orders WHERE order_id = ?", (order_id,)).fetchone()
            # 服务端明确拒绝的订单可在修正请求后再次参加后续手动扫描；不确定/已提交订单绝不自动重试。
            return row is not None and row["status"] not in {"dry_run", "rejected"}

    def record_order(self, order_id: str, status: str) -> None:
        with self._lock, self.connection:
            self.connection.execute(
                "INSERT INTO handled_orders(order_id, status, created_at) VALUES (?, ?, ?) ON CONFLICT(order_id) DO UPDATE SET status = excluded.status, created_at = excluded.created_at",
                (order_id, status, self.now()),
            )

    def claim_recipe_order(self, order_id: str, journal: dict) -> bool:
        """Record the exact order durably before sending the purchase request."""
        connection = sqlite3.connect(self.path)
        try:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                order = connection.execute("SELECT status FROM handled_orders WHERE order_id = ?", (order_id,)).fetchone()
                if order and order[0] not in {"dry_run", "rejected"}:
                    return False
                connection.execute(
                    "INSERT INTO handled_orders VALUES (?, 'recipe_submitted', ?) "
                    "ON CONFLICT(order_id) DO UPDATE SET status = excluded.status, created_at = excluded.created_at",
                    (order_id, self.now()),
                )
                self._write_recipe_journal(connection, journal)
                return True
        finally:
            connection.close()

    @staticmethod
    def _write_recipe_journal(connection: sqlite3.Connection, journal: dict, *, latest: bool = True) -> None:
        # Keep the recoverable batch and its latest snapshot in one transaction,
        # including the interval between sending a request and receiving a bill ID.
        data = json.dumps(journal, ensure_ascii=False)
        if latest:
            connection.execute(
                "INSERT INTO settings VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (RECIPE_JOURNAL, data),
            )
        if journal.get("plans") or journal.get("orders") or journal.get("pending") or journal.get("closed"):
            connection.execute(
                "INSERT INTO buff_recipe_history(id, created_at, purchase) VALUES (?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET purchase = excluded.purchase WHERE craft_state = 'ready'",
                (journal["record_id"], journal.get("created_at") or Store.now(), data),
            )

    def save_recipe_progress(self, journal: dict, *, latest: bool = True) -> None:
        with self._lock, self.connection:
            self._write_recipe_journal(self.connection, journal, latest=latest)

    def finish_recipe_orders(self, order_ids: list[str], journal: dict, *,
                             closed_order_ids: list[str] | None = None, latest: bool = True) -> None:
        with self._lock, self.connection:
            self.connection.executemany("UPDATE handled_orders SET status = 'recipe_buyer_offer' WHERE order_id = ?",
                                        ((order_id,) for order_id in order_ids))
            self.connection.executemany("UPDATE handled_orders SET status = 'rejected' WHERE order_id = ?",
                                        ((order_id,) for order_id in closed_order_ids or []))
            self._write_recipe_journal(self.connection, journal, latest=latest)

    def _import_latest_recipe(self) -> None:
        journal = self.get_setting(RECIPE_JOURNAL, None)
        if not journal:
            return
        if journal.get("uncertain") and not journal.get("pending"):
            journal["pending"] = [journal["uncertain"]]
        rows = journal.setdefault("orders", []) or journal.get("pending")
        if not rows or (journal.get("record_id") and not journal.get("pending")):
            return
        if journal.get("pending"):
            journal["uncertain"] = journal["pending"][0]
        if not journal.get("record_id"):
            first = rows[0]["order_id"]
            journal["record_id"] = sha256(f"{journal.get('receiver')}:{first}".encode()).hexdigest()
            order = self.connection.execute("SELECT created_at FROM handled_orders WHERE order_id = ?", (first,)).fetchone()
            journal["created_at"] = order["created_at"] if order else self.now()
        self.save_recipe_progress(journal)

    @staticmethod
    def _recipe_history_row(row: sqlite3.Row) -> dict:
        return {**json.loads(row["purchase"]), "id": row["id"], "created_at": row["created_at"],
                "craft_state": row["craft_state"], "craft_result": json.loads(row["craft_result"]) if row["craft_result"] else None}

    def recipe_history(self) -> list[dict]:
        with self._lock:
            rows = self.connection.execute("SELECT * FROM buff_recipe_history WHERE deleted = 0 ORDER BY created_at DESC, rowid DESC")
            return [self._recipe_history_row(row) for row in rows]

    def recipe_record(self, record_id: str) -> dict:
        with self._lock:
            row = self.connection.execute("SELECT * FROM buff_recipe_history WHERE id = ? AND deleted = 0", (record_id,)).fetchone()
            if row is None:
                raise ValueError("购买记录不存在或已删除")
            return self._recipe_history_row(row)

    def pending_recipe(self, record_id: str) -> dict:
        with self._lock:
            row = self.connection.execute(
                "SELECT purchase FROM buff_recipe_history WHERE id = ? AND deleted = 0 AND craft_state = 'ready'",
                (record_id,),
            ).fetchone()
            journal = json.loads(row["purchase"]) if row else {}
            if not journal.get("pending") or journal.get("record_id") != record_id:
                raise ValueError("购买批次不存在或已经核对，请刷新")
            return journal

    def delete_recipe_record(self, record_id: str) -> None:
        with self._lock, self.connection:
            if self.recipe_record(record_id).get("pending"):
                raise ValueError("这组有待核对订单，请先核对后再删除")
            changed = self.connection.execute(
                "UPDATE buff_recipe_history SET deleted = 1 WHERE id = ? AND deleted = 0 AND craft_state != 'submitted'",
                (record_id,),
            )
            if changed.rowcount != 1:
                raise ValueError("购买记录不存在、已删除或正在等待汰换结果")

    def claim_recipe_craft(self, record_id: str) -> None:
        with self._lock, self.connection:
            changed = self.connection.execute(
                "UPDATE buff_recipe_history SET craft_state = 'submitted' WHERE id = ? AND deleted = 0 AND craft_state = 'ready'",
                (record_id,),
            )
            if changed.rowcount != 1:
                raise ValueError("该记录已执行或已删除，请刷新购买记录")

    def finish_recipe_craft(self, record_id: str, state: str, result: dict) -> None:
        with self._lock, self.connection:
            self.connection.execute(
                "UPDATE buff_recipe_history SET craft_state = ?, craft_result = ? WHERE id = ? AND craft_state = 'submitted'",
                (state, json.dumps(result, ensure_ascii=False), record_id),
            )

    def event(self, level: str, message: str) -> None:
        with self._lock, self.connection:
            self.connection.execute("INSERT INTO events(created_at, level, message) VALUES (?, ?, ?)", (self.now(), level, message))

    def events(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self.connection.execute(
                "SELECT created_at, level, message FROM events ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(row) for row in rows]

    def clear_events(self) -> None:
        """清空展示用运行日志，不影响订单、预算或其他配置。"""

        with self._lock, self.connection:
            self.connection.execute("DELETE FROM events")
