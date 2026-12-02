"""Unit tests for CDP disconnect tracking and MuseEngine browser recovery."""
from __future__ import annotations

import os
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import cdp  # noqa: E402
import engine as engine_module  # noqa: E402


class FakeBrokenWS:
    def __init__(self, fail_on: str = "send"):
        self.connected = True
        self.closed = False
        self.fail_on = fail_on

    def send(self, _payload: str):
        if self.fail_on == "send":
            raise BrokenPipeError("broken pipe")

    def recv(self):
        if self.fail_on == "empty":
            return ""
        raise ConnectionResetError("connection reset")

    def close(self):
        self.closed = True
        self.connected = False


class FakeBrowser:
    def __init__(self, *, fail_once: bool = False):
        self.connected = True
        self.closed = False
        self.fail_once = fail_once
        self.calls: list[str] = []

    def is_connected(self) -> bool:
        return self.connected and not self.closed

    def close(self):
        self.closed = True
        self.connected = False

    def send(self, method: str, params: dict | None = None):
        self.calls.append(method)
        if self.fail_once:
            self.connected = False
            raise cdp.CDPError(f"CDP {method} 连接已断开: broken pipe")
        if method == "Target.createBrowserContext":
            return {"result": {"browserContextId": "ctx-1"}}
        if method == "Target.createTarget":
            return {"result": {"targetId": "target-1"}}
        return {"result": {}}


class FakePage:
    def __init__(self, ws_url: str, timeout: float = 180):
        self.ws_url = ws_url
        self.timeout = timeout
        self.closed = False
        self.methods: list[str] = []

    def send(self, method: str, params: dict | None = None):
        self.methods.append(method)
        return {"result": {}}

    def close(self):
        self.closed = True


class TestBrowserCdpRecovery(unittest.TestCase):
    def test_cdp_marks_disconnected_on_send_and_recv_failures(self):
        for mode in ("send", "empty", "recv"):
            client = object.__new__(cdp.CDP)
            client.ws = FakeBrokenWS(fail_on=mode)
            client.timeout = 5.0
            client._id = 0
            client._closed = False
            client._lock = cdp.threading.Lock()

            self.assertTrue(client.is_connected())
            with self.assertRaises(cdp.CDPError):
                client.send("Target.createBrowserContext")
            self.assertFalse(client.is_connected())
            self.assertTrue(client.ws.closed)

            with self.assertRaises(cdp.CDPError):
                client.send("Target.createBrowserContext")

    def test_open_page_recovers_stale_browser_connection_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = SimpleNamespace(
                cdp_port=19210,
                data_dir=tmp,
                download_dir=os.path.join(tmp, "downloads"),
                profile_dir=os.path.join(tmp, "profile"),
                profile_root=tmp,
                home_dir=tmp,
                extra_path="",
                chromium="chromium",
            )
            eng = engine_module.MuseEngine(cfg)
            stale_browser = FakeBrowser(fail_once=True)
            fresh_browser = FakeBrowser(fail_once=False)
            eng.browser = stale_browser

            def fake_start_locked():
                eng.browser = fresh_browser

            with patch.object(eng, "_start_locked", side_effect=fake_start_locked) as mock_start, \
                 patch.object(engine_module, "CDP", side_effect=FakePage):
                page = eng._open_page()

            self.assertEqual(mock_start.call_count, 1)
            self.assertTrue(stale_browser.closed)
            self.assertIs(eng.browser, fresh_browser)
            self.assertEqual(page.ws_url, "ws://127.0.0.1:19210/devtools/page/target-1")
            self.assertIn("Browser.setDownloadBehavior", page.methods)

    def test_recover_browser_preserves_fresh_browser_from_sibling_thread(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = SimpleNamespace(
                cdp_port=19210,
                data_dir=tmp,
                download_dir=os.path.join(tmp, "downloads"),
                profile_dir=os.path.join(tmp, "profile"),
                profile_root=tmp,
                home_dir=tmp,
                extra_path="",
                chromium="chromium",
            )
            eng = engine_module.MuseEngine(cfg)
            stale_browser = FakeBrowser(fail_once=True)
            fresh_browser = FakeBrowser(fail_once=False)
            eng.browser = fresh_browser

            with patch.object(eng, "_start_locked") as mock_start:
                eng._recover_browser(stale_browser)

            mock_start.assert_not_called()
            self.assertFalse(fresh_browser.closed)
            self.assertIs(eng.browser, fresh_browser)

    def test_open_page_raises_generation_error_if_recovery_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = SimpleNamespace(
                cdp_port=19210,
                data_dir=tmp,
                download_dir=os.path.join(tmp, "downloads"),
                profile_dir=os.path.join(tmp, "profile"),
                profile_root=tmp,
                home_dir=tmp,
                extra_path="",
                chromium="chromium",
            )
            eng = engine_module.MuseEngine(cfg)
            eng.browser = FakeBrowser(fail_once=True)

            with patch.object(eng, "_start_locked", side_effect=engine_module.MuseGenerationError("Chromium 启动失败")):
                with self.assertRaises(engine_module.MuseGenerationError):
                    eng._open_page()

    def test_media_refusal_text_detects_region_block_in_zh_vi_en(self):
        cases = [
            "视频生成目前在这个账号所在的国家/地区不可用，所以这段 10 秒的 16:9 视频没法生成。",
            "Video này mình không tạo được — tính năng tạo video không khả dụng cho tài khoản này ở quốc gia/khu vực của bạn.",
            "Video generation is not available in your country or region.",
        ]
        for text in cases:
            self.assertTrue(
                engine_module.MuseEngine._media_refusal_text(text, "video"),
                f"Expected region refusal match for: {text}",
            )


if __name__ == "__main__":
    unittest.main()
