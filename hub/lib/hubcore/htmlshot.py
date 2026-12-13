"""网页成果整页截图：手机（远程）看网页成果用。

网页成果不在手机中台里运行（它的脚本会跑在中台的源里，能经加密通道调中台接口），所以由 Mac 用无头浏览器
渲染、截一张整页长图给手机看：交互用不了，但内容都在。两种宽度：电脑（1280）、手机（390，2 倍图）。
缓存在 ~/.agents/hub/preview/htmlshot/，按源文件路径、修改时间、宽度命名；源文件一改就重截。
只用标准库：经 Chrome 调试协议（wsclient）截图。
"""
import base64
import hashlib
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

from . import config, thumbs, wsclient

DIR = config.HUB_HOME / "preview" / "htmlshot"
MODES = {"desktop": (1280, 1), "phone": (390, 2)}
MAX_PX = 16000          # 截图最大高度（像素）；Chrome 单张截图上限约 16384
KEEP_DAYS = 30
_lock = threading.Lock()  # 同时只开一个浏览器


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class _CDP:
    def __init__(self, ws):
        self.ws, self.n = ws, 0

    def call(self, method, params=None, timeout=30):
        self.n += 1
        mid = self.n
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        end = time.time() + timeout
        while time.time() < end:
            self.ws.settimeout(max(0.5, end - time.time()))
            _, data = self.ws.recv()
            d = json.loads(data)
            if d.get("id") == mid:
                if "error" in d:
                    raise RuntimeError(d["error"].get("message", "cdp error"))
                return d.get("result", {})
        raise TimeoutError(method)

    def wait_event(self, name, timeout):
        end = time.time() + timeout
        while time.time() < end:
            self.ws.settimeout(max(0.5, end - time.time()))
            try:
                _, data = self.ws.recv()
            except (socket.timeout, TimeoutError):
                return False
            if json.loads(data).get("method") == name:
                return True
        return False


def _prune():
    try:
        for f in DIR.glob("*"):
            if time.time() - f.stat().st_mtime > KEEP_DAYS * 86400:
                f.unlink()
    except OSError:
        pass


def _key(src, mode):
    st = os.stat(src)
    return hashlib.sha1(f"{os.path.realpath(src)}|{st.st_mtime_ns}|{st.st_size}|{mode}".encode()).hexdigest()[:24]


def shot(src, mode="desktop"):
    """返回 (jpg 路径, 是否截断)。"""
    if mode not in MODES:
        mode = "desktop"
    w, scale = MODES[mode]
    key = _key(src, mode)
    out, meta = DIR / f"{key}.jpg", DIR / f"{key}.json"
    if out.exists():
        return out, json.loads(meta.read_text()).get("truncated", False) if meta.exists() else False
    ch = thumbs.chrome()
    if not ch:
        raise RuntimeError("这台 Mac 没有可用的无头浏览器（装 Google Chrome 即可）")
    with _lock:
        if out.exists():
            return out, False
        DIR.mkdir(parents=True, exist_ok=True)
        _prune()
        port, td = _free_port(), tempfile.mkdtemp(prefix="htmlshot-")
        proc = subprocess.Popen([ch, "--headless", f"--remote-debugging-port={port}", f"--user-data-dir={td}",
                                 "--hide-scrollbars", "--no-first-run", "--disable-extensions",
                                 "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "about:blank"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            page = None
            for _ in range(150):
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=1) as r:
                        page = next((p for p in json.load(r) if p.get("type") == "page"), None)
                    if page:
                        break
                except OSError:
                    pass
                time.sleep(0.1)
            if not page:
                raise RuntimeError("无头浏览器没起来")
            ws = wsclient.WS(page["webSocketDebuggerUrl"], timeout=10)
            cdp = _CDP(ws)
            try:
                cdp.call("Page.enable")
                cdp.call("Emulation.setDeviceMetricsOverride",
                         {"width": w, "height": 900, "deviceScaleFactor": scale, "mobile": mode == "phone"})
                cdp.call("Page.navigate", {"url": Path(src).as_uri()})
                cdp.wait_event("Page.loadEventFired", 20)
                time.sleep(1.5)                               # 等字体、图表、动画落定
                h = cdp.call("Runtime.evaluate", {"returnByValue": True, "expression":
                             "Math.max(document.documentElement.scrollHeight, document.body ? document.body.scrollHeight : 0)"})
                css_h = int((h.get("result") or {}).get("value") or 900)
                limit = MAX_PX // scale
                truncated = css_h > limit
                css_h = max(300, min(css_h, limit))
                cdp.call("Emulation.setDeviceMetricsOverride",
                         {"width": w, "height": css_h, "deviceScaleFactor": scale, "mobile": mode == "phone"})
                time.sleep(0.5)
                r = cdp.call("Page.captureScreenshot",
                             {"format": "jpeg", "quality": 80, "captureBeyondViewport": True,
                              "clip": {"x": 0, "y": 0, "width": w, "height": css_h, "scale": 1}}, timeout=60)
            finally:
                ws.close()
            tmp = out.with_suffix(".part")
            tmp.write_bytes(base64.b64decode(r["data"]))
            os.replace(tmp, out)
            meta.write_text(json.dumps({"truncated": truncated, "css_height": css_h, "width": w}))
            return out, truncated
        finally:
            proc.kill()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            shutil.rmtree(td, ignore_errors=True)
