"""Release contents, offline defaults and pre-push safeguards."""

from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

import config
from scripts.build_portable import copy_app
from scripts.check_privacy import issues
from src.float_calculator import run_from_config


class DistributionTests(unittest.TestCase):
    def test_portable_includes_local_readme_links_and_config(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            copy_app(root)
            self.assertTrue((root / "config.py").is_file())
            self.assertFalse((root / "data/private").exists())
            for name in ("README.md", "README.en.md"):
                text = (root / name).read_text(encoding="utf8")
                for link in re.findall(r"\]\(([^)]+)\)", text):
                    if not link.startswith(("https://", "http://", "#")):
                        self.assertTrue((root / link).is_file(), link)

    def test_offline_calculation_preserves_input_and_separates_demo(self):
        with tempfile.TemporaryDirectory() as folder, patch("src.app_config.PROJECT_DIR", Path(folder)):
            def calculate(**kwargs):
                return run_from_config(config, announce=False, requested_target="0.2",
                                       precision="0.000001", **kwargs)

            demo = calculate()
            self.assertEqual(len(demo.summary.groups), 1)
            source = Path(folder) / config.INPUT_FILE
            original = "0.2\n" * 11
            source.write_text(original, encoding="utf8")
            result = calculate()
            self.assertNotEqual(result.result_path, demo.result_path)
            self.assertEqual(len(result.summary.remaining), 1)
            with self.assertRaises(ValueError):
                calculate(result_path_override=source)
            self.assertEqual(source.read_text(encoding="utf8"), original)

    def test_sensitive_material(self):
        samples = [
            ("data/private/x", b"\0"),
            ("buff_auto_buy/runtime/x", b""),
            ("account.maFile", b""),
            ("sample.txt", b"0.123456\n" * 15),
            ("items.txt", b"name\twear\n" + b"example\t0.123456\n" * 10),
            ("test.py", b"7656119" + b"1" * 10),
            ("app.js", b"session=" + b"x" * 32),
            ("backup.json", b'{"refresh_token":"' + b"x" * 32 + b'"}'),
        ]
        for path, data in samples:
            self.assertTrue(list(issues(path, data)), path)
        self.assertTrue(list(issues("commit", b"author A <a@example.com> 0 +0000", True)))
        self.assertFalse(list(issues("app.js", b"refresh_token: latestRefreshToken")))
