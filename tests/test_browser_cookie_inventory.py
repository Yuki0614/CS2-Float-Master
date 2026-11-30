"""Browser Cookie import and manual inventory refresh stay safe and observable."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from buff_auto_buy.service import BuffAuthenticationError, BuffGateway, BuyerService
from buff_auto_buy.store import Store


class BrowserCookieInventoryTests(unittest.TestCase):
    def test_invalid_browser_cookie_keeps_previous_saved_cookie(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "state.db")
            try:
                buyer = BuyerService(store)
                store.set_cookie("session=old; csrf_token=old")
                with self.assertRaises(BuffAuthenticationError):
                    buyer.import_browser_cookie("session=new")
                self.assertEqual(store.cookie(), "session=old; csrf_token=old")
            finally:
                store.close()

    def test_cookie_is_saved_only_after_inventory_validation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "state.db")
            try:
                buyer = BuyerService(store)
                buyer.add_account("测试账号", "11111111111111111")
                store.set_cookie("session=old; csrf_token=old")
                with patch.object(BuffGateway, "inventory_count", side_effect=BuffAuthenticationError("登录已失效")):
                    with self.assertRaises(BuffAuthenticationError):
                        buyer.import_browser_cookie("session=new; csrf_token=new")
                self.assertEqual(store.cookie(), "session=old; csrf_token=old")
                with patch.object(BuffGateway, "inventory_count", return_value=17):
                    message = buyer.import_browser_cookie("session=new; csrf_token=new")
                self.assertIn("17 件", message)
                self.assertEqual(store.cookie(), "session=new; csrf_token=new")
            finally:
                store.close()

    def test_refresh_all_inventory_updates_each_saved_count(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "state.db")
            try:
                buyer = BuyerService(store)
                store.set_cookie("session=fake; csrf_token=fake")
                buyer.add_account("甲", "11111111111111111")
                buyer.add_account("乙", "76561198000000001")
                with patch.object(BuffGateway, "inventory_count", side_effect=[12, 31]) as count:
                    results = buyer.sync_all_inventory()
                self.assertEqual(count.call_count, 2)
                self.assertEqual([item["item_count"] for item in results], [12, 31])
                self.assertEqual(store.inventory("76561198000000001")["item_count"], 31)
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
