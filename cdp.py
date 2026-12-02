"""极简 Chrome DevTools Protocol 客户端（仅依赖 websocket-client / requests）。"""
from __future__ import annotations

import json
import time

import threading

import requests
import websocket


class CDPError(RuntimeError):
    pass


class CDP:
    def __init__(self, ws_url: str, timeout: float = 90.0, max_size: int = 256 << 20):
        # Local CDP must never traverse system HTTP_PROXY/HTTPS_PROXY on Windows/macOS.
        self.ws = websocket.create_connection(
            ws_url,
            timeout=timeout,
            max_size=max_size,
            http_no_proxy=["127.0.0.1", "localhost", "::1"],
        )
        self.timeout = timeout
        self._id = 0
        self._closed = False
        self._lock = threading.Lock()

    def _mark_disconnected(self):
        self._closed = True
        ws = getattr(self, "ws", None)
        if ws is not None:
            try:
                ws.close()
            except Exception:  # noqa: BLE001
                pass

    def is_connected(self) -> bool:
        return bool(
            not getattr(self, "_closed", False)
            and getattr(self, "ws", None)
            and getattr(self.ws, "connected", False)
        )

    def send(self, method: str, params: dict | None = None, timeout: float | None = None):
        with self._lock:
            if getattr(self, "_closed", False):
                raise CDPError(f"CDP {method} 连接已关闭")
            self._id += 1
            mid = self._id
            try:
                self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
            except Exception as exc:  # noqa: BLE001
                self._mark_disconnected()
                raise CDPError(f"CDP {method} 发送失败: {exc}") from exc
            deadline = time.time() + (timeout or self.timeout)
            while time.time() < deadline:
                try:
                    raw = self.ws.recv()
                    if not raw:
                        self._mark_disconnected()
                        raise CDPError(f"CDP {method} 连接已关闭")
                    msg = json.loads(raw)
                except websocket.WebSocketTimeoutException:
                    continue
                except (websocket.WebSocketConnectionClosedException, OSError, EOFError) as exc:
                    self._mark_disconnected()
                    raise CDPError(f"CDP {method} 连接已断开: {exc}") from exc
                except CDPError:
                    raise
                except Exception:  # noqa: BLE001
                    continue
                if msg.get("id") == mid:
                    if "error" in msg:
                        raise CDPError(f"{method}: {msg['error']}")
                    return msg
            raise TimeoutError(f"CDP {method} 超时")

    def js(self, expr: str, await_promise: bool = False, timeout: float | None = None):
        r = self.send("Runtime.evaluate",
                      {"expression": expr, "returnByValue": True,
                       "awaitPromise": await_promise}, timeout)
        res = r.get("result", {}).get("result", {})
        if "value" in res:
            return res["value"]
        return r.get("result")

    def pump(self, seconds: float, on_event=None, sock_timeout: float = 2.0):
        """在 seconds 秒内持续读取事件，交给回调处理。"""
        end = time.time() + seconds
        self.ws.settimeout(sock_timeout)
        while time.time() < end:
            try:
                ev = json.loads(self.ws.recv())
            except Exception:  # noqa: BLE001
                continue
            if on_event and "method" in ev:
                on_event(ev)

    def close(self):
        with self._lock:
            self._mark_disconnected()


def http_json(url: str, timeout: float = 5.0):
    # Bypass Windows/OS system proxy settings for local loopback CDP endpoints.
    with requests.Session() as session:
        session.trust_env = False
        return session.get(url, timeout=timeout).json()
