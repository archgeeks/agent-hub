"""打包远程网页（部署到 Cloudflare 的 relay/dist）：中台网页（web/）原样 + 远程外壳（relay/app/）。

- index.html 由 web/index.html 改出：样式换到 /hub/、去掉中台脚本（外壳登录好之后按 hub-scripts 顺序加载）、
  加上 manifest、外壳样式和 /remote.js。
- sw.js 由 relay/app/sw.tmpl.js 填进版本号（文件内容的哈希）、要缓存的外壳文件和每个文件的哈希。
本机的「远程设备」面板（devices.js、二维码库）不带上去：配对、撤销只能在 Mac 本机。
"""
import hashlib
import json
import re
import shutil
from pathlib import Path

SKILL = Path(__file__).resolve().parents[2]
WEB, APP, DIST = SKILL / "web", SKILL / "relay" / "app", SKILL / "relay" / "dist"
HUB_SCRIPTS = ["xfer.js", "files.js", "upload.js", "items.js", "quick.js", "lightbox.js", "review.js", "flow.js", "portal.js", "app.js", "live.js", "newproj.js"]
TERM_VENDOR = ["xterm.mjs", "xterm.css", "addon-fit.mjs"]
HEAD = """<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover, interactive-widget=resizes-content">
<meta name="theme-color" content="#171716">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-title" content="数智中台">
<meta name="referrer" content="no-referrer">
<meta name="hub-scripts" content='__SCRIPTS__'>
<link rel="manifest" href="/manifest.webmanifest">
<link rel="apple-touch-icon" href="/apple-touch-icon.png?v=5">
<link rel="stylesheet" href="/hub/style.css">
<link rel="stylesheet" href="/remote.css">
<script src="/hub/theme.js"></script>"""


def build(out=DIST):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    for p in out.iterdir():          # 清空里面的东西，不删目录本身（wrangler dev 正盯着它，删目录会把它弄崩）
        shutil.rmtree(p) if p.is_dir() else p.unlink()
    shutil.copytree(APP, out, ignore=shutil.ignore_patterns("sw.tmpl.js", ".DS_Store"), dirs_exist_ok=True)
    # 安全策略里允许连的中继地址：从本机中继配置（relay.json 的 url）填进去；没配就只允许同源
    hd = out / "_headers"
    if hd.exists():
        try:
            from . import relay as _r
            url = (_r._load(_r.CFG, {}).get("url") or "").rstrip("/")
        except Exception:
            url = ""
        host = re.sub(r"^https?://", "", url) if url.startswith("https://") else ""
        hd.write_text(hd.read_text(encoding="utf-8").replace("__RELAY_WSS__", f"wss://{host} " if host else ""), encoding="utf-8")
    (out / "hub").mkdir()
    for name in HUB_SCRIPTS + ["style.css", "term.js", "theme.js"]:   # theme.js：外观，<head> 里同步加载      # term.js：网页终端（模块，外壳按需 import）
        shutil.copy2(WEB / name, out / "hub" / name)
    (out / "vendor").mkdir(exist_ok=True)
    for name in TERM_VENDOR:                                  # xterm 和本机中台共用一份（web/vendor）
        shutil.copy2(WEB / "vendor" / name, out / "vendor" / name)
    html = (WEB / "index.html").read_text(encoding="utf-8")
    html = re.sub(r'<meta name="viewport"[^>]*>\n?', "", html)
    html = re.sub(r'<script src="[^"]*"></script>\n?', "", html)          # 中台脚本外壳登录后再加载（theme.js 在下面的 HEAD 里重新加上）
    html = html.replace('<link rel="stylesheet" href="/style.css">',
                        HEAD.replace("__SCRIPTS__", json.dumps(["/hub/" + s for s in HUB_SCRIPTS])))
    html = html.replace("</body>", '<script type="module" src="/remote.js"></script>\n</body>')
    (out / "index.html").write_text(html, encoding="utf-8")
    files = sorted(p for p in out.rglob("*") if p.is_file())
    ver = hashlib.sha256(b"".join(p.read_bytes() for p in files)).hexdigest()[:12]
    shell = ["/", "/remote.js", "/remote.css", "/e2e.js", "/manifest.webmanifest", "/icon-192.png",
             "/vendor/xterm.mjs", "/vendor/xterm.css", "/vendor/addon-fit.mjs"] + ["/hub/" + s for s in HUB_SCRIPTS + ["style.css", "term.js", "theme.js"]]
    sw = (APP / "sw.tmpl.js").read_text(encoding="utf-8").replace("__VERSION__", ver).replace("__SHELL__", json.dumps(shell))
    sw = sw.replace("__HASH__", json.dumps({u: hashlib.sha256((out / u[1:]).read_bytes()).hexdigest()[:16] for u in shell if u != "/"}))
    (out / "sw.js").write_text(sw, encoding="utf-8")
    return {"dir": str(out), "files": len(files) + 1, "version": ver}
