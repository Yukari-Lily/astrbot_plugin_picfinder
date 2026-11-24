"""Integrated browser core tests that do not launch Chromium."""

import asyncio
import os
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from browser_core import Snapshot, UrlRejected, format_snapshot, is_blank_page, normalize_url  # noqa: E402
from browser_core.manager import _playwright_subprocess_env  # noqa: E402


class TestBrowserCore(unittest.TestCase):
    def test_url_normalization(self):
        self.assertEqual(normalize_url("example.com"), "https://example.com/")
        self.assertEqual(normalize_url("https://example.com/a?b=1#x"), "https://example.com/a?b=1")
        with self.assertRaises(UrlRejected):
            normalize_url("http://127.0.0.1:8080/")
        with self.assertRaises(UrlRejected):
            normalize_url("file:///etc/passwd")
        self.assertEqual(normalize_url("http://127.0.0.1:8080/", allow_local=True), "http://127.0.0.1:8080/")

    def test_snapshot_format(self):
        snapshot = Snapshot(
            url="https://example.com/",
            title="Example",
            text="hello",
            text_length=5,
            scroll={"y": 0, "height": 100, "viewport": 50},
            elements=[{"ref": "e1", "tag": "a", "name": "link", "href": "https://example.com/x"}],
            element_count=1,
        )
        text = format_snapshot(snapshot)
        self.assertIn("URL: https://example.com/", text)
        self.assertIn("- e1 a", text)
        self.assertIn("untrusted data", text)

    def test_blank_page_detection(self):
        # 打开 X 链接时只有一具空壳：不能把白图发到群里
        self.assertTrue(is_blank_page({"text": 0, "media": 0, "elements": 0, "height": 0}))
        self.assertTrue(is_blank_page({"text": 3, "media": 0, "elements": 2, "height": 40}))
        # 有正文 / 有图 / 有内容结构 / body 有高度 都不算空白
        self.assertFalse(is_blank_page({"text": 120, "media": 0, "elements": 0, "height": 0}))
        self.assertFalse(is_blank_page({"text": 0, "media": 2, "elements": 0, "height": 0}))
        self.assertFalse(is_blank_page({"text": 0, "media": 0, "elements": 40, "height": 0}))
        self.assertFalse(is_blank_page({"text": 0, "media": 0, "elements": 0, "height": 900}))
        # 拿不到统计信息时按「不空白」处理，别吞掉正常截图
        self.assertFalse(is_blank_page({}))
        self.assertFalse(is_blank_page(None))

    def test_install_env_puts_playwright_on_path(self):
        # 装了 playwright 时，子进程也要能 import 到它（桌面版把它装在独立目录里）
        fake = types.SimpleNamespace(__file__="/opt/pw/playwright/__init__.py")
        with mock.patch.dict(sys.modules, {"playwright": fake}):
            env = _playwright_subprocess_env()
        self.assertEqual(env["PYTHONPATH"].split(os.pathsep)[0], "/opt/pw")

    def test_ensure_ready_skips_custom_executable(self):
        from browser_core.manager import BrowserConfig, BrowserManager

        manager = BrowserManager(BrowserConfig(executable_path="/usr/bin/chrome"))
        asyncio.run(manager.ensure_ready())  # 指定了可执行文件就不下载

    def test_ensure_ready_refuses_without_auto_install(self):
        from browser_core.manager import BrowserConfig, BrowserError, BrowserManager

        manager = BrowserManager(BrowserConfig(auto_install_browser=False))
        with mock.patch.object(BrowserManager, "_start_playwright", new=mock.AsyncMock(return_value=None)):
            with mock.patch("browser_core.manager._full_chromium_executable", return_value=""):
                with self.assertRaises(BrowserError):
                    asyncio.run(manager.ensure_ready())

    def test_check_system_libs_is_quiet_without_executable(self):
        from browser_core.manager import BrowserConfig, BrowserManager

        manager = BrowserManager(BrowserConfig())
        with mock.patch("browser_core.manager._full_chromium_executable", return_value=""):
            asyncio.run(manager._check_system_libs())  # 没装就不吭声，不抛

    def test_download_failure_is_remembered(self):
        # 下载失败一次就别每次搜图都再等一次长下载
        from browser_core.manager import BrowserConfig, BrowserError, BrowserManager

        manager = BrowserManager(BrowserConfig())
        manager._install_error = "Chromium 没装好：下载失败"
        with mock.patch.object(BrowserManager, "_start_playwright", new=mock.AsyncMock(return_value=None)):
            with mock.patch("browser_core.manager._full_chromium_executable", return_value=""):
                with self.assertRaises(BrowserError) as ctx:
                    asyncio.run(manager.ensure_ready())
        self.assertIn("下载失败", str(ctx.exception))

    def test_chromium_present_trusts_playwright(self):
        # PLAYWRIGHT_BROWSERS_PATH=0 之类会把浏览器装在猜不到的目录，得问 playwright 自己
        from browser_core.manager import BrowserConfig, BrowserManager

        manager = BrowserManager(BrowserConfig())
        fake = mock.Mock()
        fake.chromium.executable_path = "/nonexistent/chrome"
        manager._playwright = fake
        with mock.patch("browser_core.manager._full_chromium_executable", return_value=""):
            self.assertFalse(manager._chromium_present())
        fake.chromium.executable_path = sys.executable
        self.assertTrue(manager._chromium_present())

    def test_full_chromium_executable_matches_new_layout(self):
        # 新版 x64 构建解压出 chrome-linux64/，旧代码只认 chrome-linux/ 会找不到
        import tempfile

        from browser_core.manager import _full_chromium_executable

        with tempfile.TemporaryDirectory() as tmp:
            exe = os.path.join(tmp, "chromium-1255", "chrome-linux64", "chrome")
            os.makedirs(os.path.dirname(exe))
            open(exe, "w").close()
            with mock.patch.dict(os.environ, {"PLAYWRIGHT_BROWSERS_PATH": tmp}):
                self.assertEqual(_full_chromium_executable(), exe)

    def test_error_text_keeps_browser_logs(self):
        from browser_core.manager import _error_text

        text = _error_text(RuntimeError("Failed to launch\n\nBrowser logs:\n<launching> libnss3.so missing"))
        self.assertIn("libnss3.so", text)
        self.assertNotIn("\n", text)

    def test_tail_text_reads_end_of_file(self):
        import tempfile

        from browser_core.manager import _tail_text

        with tempfile.NamedTemporaryFile("wb", delete=False) as handle:
            handle.write(b"x" * 1000 + b"cannot open display :99")
            path = handle.name
        try:
            self.assertIn("cannot open display", _tail_text(path))
        finally:
            os.unlink(path)
        self.assertEqual(_tail_text("/nonexistent/xvfb.log"), "无输出")

    def test_set_logger_swaps_sink(self):
        from browser_core.manager import _logger, set_logger

        fake = mock.Mock()
        set_logger(fake)
        try:
            self.assertIs(_logger(), fake)
        finally:
            set_logger(None)
        self.assertIsNot(_logger(), fake)


if __name__ == "__main__":
    unittest.main()
