"""远程中继连接（第 2 步）：中台主动连 Cloudflare 上的中继（wss://<域名>/ws/mac），手机、其他电脑经中继和中台说话。

- 中继只转发密文（e2e.py）。配对时 Mac 为每台设备生成：设备号、通行码（中继只存它的哈希，用来放行连接）、
  端到端主密钥（只在二维码网址的 # 后面，中继拿不到）。
- 每条设备消息都要解得开、带着这次会话的编号和递增序号，否则丢弃（防重放）。
- 应用锁（2026-12-04 用户定）：配对给的是半把钥匙 S；登录时设备用「S + 远程密码」推出登录钥匙（密码不出设备、
  不经 Cloudflare），Mac 解得开才算密码对，同一设备连错 5 次锁死（撤销）；登录成功 Mac 发会话钥匙，
  3 天没用或满 30 天作废，要重输密码。消息第一个字节标明用哪把钥匙：P 登录、S 会话、X 明文提示（只说「密码错」「过期」）。
- 设备能做的事 = 远程打开完整中台：经加密通道转发白名单里的中台接口和项目文件（ALLOW_GET / ALLOW_POST）；
  接上经 hub run 启动的终端；配对、撤销、在 Mac 屏幕上弹窗的操作只能在本机。中台不自动回答、不自动批准。
- 文件：≤ 10MB 传原件；更大的图片给预览（sips），PDF 按页出图（pdftoppm），视频按片段（Range），其他只给「取原件」。
- 网页推送（2026-12-04 上线；同日用户定移除 Bark，手机提醒只走这里）：设备开通知后把推送订阅交给中继；Mac 用这台设备的推送钥匙
  （HMAC(配对时的半把钥匙 S, "hub-push")，和登录状态无关）加密通知，交给中继按 Web Push 标准发出。中继、推送服务都解不开。
- 配置 ~/.agents/hub/relay.json（600）：{url, mac_token, enabled, pw_salt, pw_p}
  设备 ~/.agents/hub/devices.json（600）：{设备号: {key(S), state, name, ua, created, paired, seen, exp, fails, ks, ks_issued, ks_used}}
"""
import collections
import hashlib
from pathlib import Path
import hmac
import json
import mimetypes
import random
import os
import re
import secrets
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request
import zlib
from concurrent.futures import ThreadPoolExecutor
import select
import socket
import struct
import threading
import time

from . import awake, config, e2e, remote, wsclient, drop

CFG = config.HUB_HOME / "relay.json"
DEVS = config.HUB_HOME / "devices.json"
PAIR_TTL = 10 * 60          # 配对二维码有效期（秒）
PAIR_LOGIN = 30 * 60        # 配对链接被打开（设备连上中继）后，这么久内要输对远程密码，过时作废（2026-12-18）
HEARTBEAT = 15              # 多久给中继发一次心跳（秒）；中继 45 秒没收到就当 Mac 失联
IDLE_DEAD = 35              # 这么久没收到中继任何数据就当断线，重连
TICK = 5                    # 心跳线程多久醒一次；醒晚了 WOKE 秒以上 = 电脑刚睡醒，旧连接多半已死，马上重连
WOKE = 10
BACKOFF, STABLE = (0.5, 1, 2, 4, 8, 15), 30       # 重连间隔（各加 ±30% 随机）；连上稳定这么久后从头算
INPUT_MAX = 64 * 1024
LIVE_PUSH = 2               # 在线列表多久看一次有没有变化（秒）
WATCH_GAP = 15              # 总览、传送门多久看一次有没有变化（秒）；没有页面开着时不看
Z_MIN = 1024                # 接口内容超过这么大才压缩
VOLATILE = {"now", "at", "last_scan", "last_poll_ok_at"}        # 每次都变、但不算「有变化」的字段
PW_ITER = 310_000           # 远程密码 PBKDF2-SHA256 轮数（浏览器 WebCrypto 同样算）
KS_IDLE = 3 * 86400         # 会话钥匙：这台设备连续这么久没用就作废
KS_MAX = 30 * 86400         # 会话钥匙：最长有效期
MAX_FAILS = 5               # 同一设备连续输错密码这么多次就锁死（撤销）
SESS_MAX = 3                # 每台设备最多同时保留几个会话（多个页面 / 标签页各一个；超出淘汰最旧的）
RESUME_KEEP = 120           # 断线后会话、终端接续保留多久（秒）：这期间连回来接着用，不用重新握手、重新接终端
IDEM_MAX, IDEM_KEEP, IDEM_BODY = 200, 600, 64 * 1024      # 写操作去重：每台设备记多少条、记多久（秒）、正文多大以内原样留着
TID_MAX = 200               # 每台设备记住最近多少段送到过的文字编号（去重用，只在内存里）
REHELLO_GAP = 10            # 「请重新握手」提示：同一台设备多少秒最多发一次
SMALL = 10 * 1024 * 1024    # ≤ 这么大的文件直接传原件
ORIG_MAX = 300 * 1024 * 1024    # 取原件的上限（浏览器里要整份解密、拼起来）
RANGE_CAP = 4 * 1024 * 1024     # 视频等按片段取时，一次最多给这么多
PART = 128 * 1024           # 加密通道里一条消息最多带这么多正文（原来 768KB：慢网下一块好几秒，心跳、按键都排在后面）
BULK_PART = 64 * 1024       # 文件、图片一块多大：小一点，按键最多等这一块
WIN0, WIN_MIN, WIN_MAX, WIN_STUCK = 256 * 1024, 128 * 1024, 4 * 1024 * 1024, 15      # 文件的在途上限：起步、最小、最大；多少秒没确认就当丢了
PREVIEW_DIR = config.HUB_HOME / "preview"
LANES, LANE_IDLE, LANE_DEAD, LANE_RETRY = 4, 45, 12, 300      # 取原件时另开几条连接、闲多少秒关、多少秒没回应算断、开不成多少秒后再试
SPEED_MAX = 8 * 1024 * 1024     # 测速：一次最多回这么多随机字节
VIDEO_PV = ["-vf", "scale=-2:'min(720,ih)'", "-b:v", "1500k", "-maxrate", "2000k", "-bufsize", "3000k",
            "-c:a", "aac", "-b:a", "96k", "-ac", "2", "-movflags", "+faststart", "-tag:v", "avc1"]   # 远程看视频的预览版：720p、约 1.6 Mbps
PUSH_TTL = 4 * 3600         # 设备离线时推送服务替它留多久


def retry_wait(fails):
    return BACKOFF[min(fails, len(BACKOFF) - 1)] * random.uniform(0.7, 1.3)


def squeeze(sess, data):
    """接口 JSON 压缩（对方声明了 z 才压）：返回 (头里要加的, 正文)。只压 Mac 发出的接口内容；先压缩再加密的取舍见 docs/design.md。"""
    if "z" not in sess.caps or len(data) <= Z_MIN:
        return {}, data
    c = zlib.compressobj(6, zlib.DEFLATED, -15)
    return {"z": 1, "rawlen": len(data)}, c.compress(data) + c.flush()


def steady(x):
    """去掉每次都变的字段，用来比「有没有变化」。"""
    if isinstance(x, dict):
        return {k: steady(v) for k, v in x.items() if k not in VOLATILE and not (k == "last" and isinstance(v, dict))}
    return [steady(v) for v in x] if isinstance(x, list) else x


def push_box(s_key):
    """推送钥匙：只用来加密发给这台设备的通知（Service Worker 里解）。"""
    return e2e.Box(hmac.new(s_key, b"hub-push", hashlib.sha256).digest())

# 远程能调的中台接口（用户定 2026-12-04）：配对 / 撤销、在 Mac 屏幕上弹窗的（访达、本机程序、跳 Terminal、测试通知）不在里面
ALLOW_GET = re.compile(r"^/api/(ping|speedtest|overview|recent|inbox|files|search|flow|live|live/screen|portal|drop|fs/(list|recent|projects|find|stat|hash)|(fs/thumb|drop/file|project|session|item|thumb|cover|flow/thumb|htmlshot)/.+)$")
ALLOW_POST = re.compile(r"^/api/(speedtest|scan|flow/stop|flow/go|live/settings|live/send|live/close|summarize|project/summaries|item/status|item/comment|item/review|resume|quick|portal/send-item|portal/assign|portal/skip|portal/clip|portal/upload|drop/seen|drop/del"
                        r"|project/confirm|project/ignore|project/new|project/session|upload|upload/begin|upload/part|upload/end|upload/cancel|project/remove|project/remove-info|project/restore)$")


BULK = re.compile(r"^/(f/|api/(fs/thumb|cover|thumb|htmlshot|flow/thumb|speedtest|drop/file)[/?])")       # 文件、图片：让着按键和列表


def dname(rec):
    """设备显示的名字：用户在「远程设备」里起的（alias）优先；设备自己报的名字每次登录都会重写，所以分开存。"""
    return rec.get("alias") or rec.get("name")


def allowed(method, path):
    p = path.split("?", 1)[0]
    if p.startswith("/f/"):
        return method == "GET"
    return bool((ALLOW_GET if method == "GET" else ALLOW_POST if method == "POST" else re.compile("$^")).match(p))


def pw_derive(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PW_ITER, 32)


def kpw(s_key, p):
    """登录钥匙 = HMAC(半把钥匙 S, "hub-pw:" + 密码推出的 P)。"""
    return hmac.new(s_key, b"hub-pw:" + p, hashlib.sha256).digest()


def set_password(password):
    """设 / 改远程密码：所有设备的会话钥匙作废，下次打开都要输新密码（不用重新配对）。"""
    if len(password) < 8:
        raise ValueError("密码至少 8 位")
    cfg = _load(CFG, {})
    salt = cfg.get("pw_salt") or e2e.b64u(os.urandom(16))
    cfg.update(pw_salt=salt, pw_p=pw_derive(password, e2e.unb64u(salt)).hex())
    _save(CFG, cfg)
    devs = _load(DEVS, {})
    for r in devs.values():
        for k in ("ks", "ks_issued", "ks_used"):
            r.pop(k, None)
        r["fails"] = 0
    _save(DEVS, devs)


def _load(p, default):
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        return d if isinstance(d, type(default)) else default
    except (OSError, ValueError):
        return default


def _save(p, d):
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
    os.replace(tmp, p)


def _sha(s):
    return hashlib.sha256(s.encode()).hexdigest()


def frame(head, payload=b""):
    h = json.dumps(head, separators=(",", ":")).encode()
    return struct.pack(">H", len(h)) + h + payload


def parse(buf):
    n = struct.unpack(">H", buf[:2])[0]
    return json.loads(buf[2:2 + n]), buf[2 + n:]


def setup(url):
    """写 relay.json（新的 Mac 通行码），返回要放进 Worker 的哈希。"""
    cfg = _load(CFG, {})
    cfg.update(url=url.rstrip("/"), mac_token=secrets.token_urlsafe(32), enabled=True)
    _save(CFG, cfg)
    # Worker 配置：仓库里只有示例（wrangler.example.toml），按你的域名生成 wrangler.toml（已有就不动）
    rd = Path(__file__).resolve().parents[2] / "relay"
    host = re.sub(r"^https?://", "", url.rstrip("/")).split("/")[0]
    if url.startswith("https://") and (rd / "wrangler.example.toml").exists() and not (rd / "wrangler.toml").exists():
        (rd / "wrangler.toml").write_text((rd / "wrangler.example.toml").read_text(encoding="utf-8").replace("hub.example.com", host), encoding="utf-8")
    return _sha(cfg["mac_token"])


# launchd 起的服务 PATH 只有 /usr/bin:/bin:/usr/sbin:/sbin，Homebrew 装的 pdftoppm、pdfinfo 找不到（2026-12-04 踩过）
TOOL_PATH = os.pathsep.join([os.environ.get("PATH", ""), "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin"])


def _tool(name):
    p = shutil.which(name, path=TOOL_PATH)
    if not p:
        raise RuntimeError(f"这台 Mac 上没有 {name}")
    return p


PIDX = PREVIEW_DIR / "index.json"      # 预览 → 原片（路径、大小、修改时间）：原片删了或改了，预览马上清
PIDX_LOCK = threading.Lock()
PREVIEW_DAYS = 30
PREVIEW_CAP_GB = 5                      # 默认总容量上限；settings.json 的 preview_cap_gb 可改（用户定 2026-12-05）


def _cache(src, tag, ext):
    st = os.stat(src)
    key = hashlib.sha1(f"{src}|{st.st_size}|{st.st_mtime}|{tag}".encode()).hexdigest()
    PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
    out = PREVIEW_DIR / f"{key}.{ext}"
    with PIDX_LOCK:
        idx = _load(PIDX, {})
        if out.name not in idx:
            idx[out.name] = [src, st.st_size, st.st_mtime]
            _save(PIDX, idx)
    if out.exists():
        os.utime(out)               # 用一次续一次命：最近看过的留着，清的时候先清最久没看的
    return out


def _cap_bytes():
    try:
        v = float(json.loads((config.HUB_HOME / "settings.json").read_text(encoding="utf-8")).get("preview_cap_gb", PREVIEW_CAP_GB))
    except (OSError, ValueError, AttributeError):
        v = PREVIEW_CAP_GB
    return int(max(0.2, v) * 1024 ** 3)


def _pfiles():
    """缓存里的预览文件（不含索引、正在转的 .part）。"""
    try:
        return [f for f in PREVIEW_DIR.iterdir() if f.is_file() and f.name != PIDX.name and ".part." not in f.name and not f.name.endswith(".tmp")]
    except OSError:
        return []


def preview_stats():
    fs = _pfiles()
    return {"bytes": sum(f.stat().st_size for f in fs), "n": len(fs), "cap": _cap_bytes()}


def prune_previews(days=PREVIEW_DAYS, cap=None):
    """远程看大图、PDF 页、视频时按需生成的预览，按顺序清：① 原片没了或改了的 ② 30 天没人看的
    ③ 总量超过上限，从最久没看的删起（2026-12-05）。返回删了几个。"""
    cap = _cap_bytes() if cap is None else cap
    cut, n = time.time() - days * 86400, 0
    with PIDX_LOCK:
        idx = _load(PIDX, {})
        for name, (src, size, mtime) in list(idx.items()):
            f = PREVIEW_DIR / name
            try:
                st = os.stat(src)
                gone = st.st_size != size or st.st_mtime != mtime
            except OSError:
                gone = True
            if gone or not f.exists():
                try:
                    if f.exists():
                        f.unlink(); n += 1
                except OSError:
                    pass
                idx.pop(name, None)
        fs = []
        for f in _pfiles():
            try:
                st = f.stat()
            except OSError:
                continue
            if st.st_mtime < cut:
                try:
                    f.unlink(); n += 1; idx.pop(f.name, None)
                except OSError:
                    pass
            else:
                fs.append((st.st_mtime, st.st_size, f))
        total = sum(x[1] for x in fs)
        for _, size, f in sorted(fs, key=lambda x: x[0]):          # 最久没看的先删
            if total <= cap:
                break
            try:
                f.unlink(); n += 1; total -= size; idx.pop(f.name, None)
            except OSError:
                pass
        _save(PIDX, idx)
    return n


def clear_previews():
    """本机「远程设备」面板的「清空」：删掉全部预览（正在转的不动）。"""
    n = 0
    for f in _pfiles():
        try:
            f.unlink(); n += 1
        except OSError:
            pass
    with PIDX_LOCK:
        _save(PIDX, {})
    return n


# ---------- 远程看视频的预览版（2026-12-05，用户：经中继看大视频常打不开）----------
# 超过 SMALL 的视频，远程第一次打开时在后台转一份 720p 预览版（苹果硬件编码，不行再用软件编码），转好缓存在 preview/，
# 和大图预览一样 30 天没人看就清。一次只转一个，其余排队；页面轮询 ?vprep=1 看进度。
VJOBS, VLOCK, VSEM = {}, threading.Lock(), threading.Semaphore(1)


def _vdur(src):
    try:
        r = subprocess.run([_tool("ffprobe"), "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", src],
                           capture_output=True, text=True, timeout=60)
        return float(r.stdout.strip() or 0)
    except Exception:
        return 0.0


def _vtranscode(src, out, job):
    with VSEM:
        job["queued"] = False
        dur = job["dur"] = _vdur(src)
        tmp = out.with_name(out.stem + ".part.mp4")
        err = ""
        for enc in (["-c:v", "h264_videotoolbox"], ["-c:v", "libx264", "-preset", "veryfast"]):
            try:
                pr = subprocess.Popen([_tool("ffmpeg"), "-y", "-v", "error", "-nostats", "-progress", "pipe:1", "-i", src, *enc, *VIDEO_PV, str(tmp)],
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                for line in pr.stdout:
                    if line.startswith("out_time_us=") and dur > 0:
                        try:
                            job["p"] = min(0.99, int(line.split("=", 1)[1]) / 1e6 / dur)
                        except ValueError:
                            pass
                err = (pr.stderr.read() or "").strip().splitlines()[-1:] or [""]
                err = err[0][:200]
                if pr.wait() == 0 and tmp.exists() and tmp.stat().st_size > 0:
                    os.replace(tmp, out)
                    job.update(p=1.0, done=True)
                    try:
                        prune_previews()
                    except Exception:
                        pass
                    _log(f"video preview ok {os.path.getsize(src)}→{out.stat().st_size} 字节 enc={enc[1]}")
                    return
            except Exception as e:
                err = str(e)[:200]
        try:
            tmp.unlink()
        except OSError:
            pass
        job["err"] = err or "转码失败"
        _log(f"video preview fail {job['err']}")


# 超过这么大的视频，远程时先转 720p 预览版再看（用户实测 2026-12-06：码率 2.1 Mbps 的 80MB 原片经海外中继边收边播仍要等、
# 中途卡；转成 30MB 的 720p 一次转好、一次看完体验好得多。所以不按码率判断，只按大小）
VIDEO_PV_MIN = 30 * 1024 * 1024


def video_preview(src, start=True):
    """返回 (预览版路径或 None, 状态)。没有就按需在后台开转。"""
    out = _cache(src, "v720b1500", "mp4")
    if out.exists():
        return out, {"ready": True, "p": 1.0, "psize": out.stat().st_size}
    with VLOCK:
        job = VJOBS.get(str(out))
        if job and job.get("err") and time.time() - job.get("t", 0) > 600:
            job = None                                   # 失败的 10 分钟后允许重试
        if not job and start:
            job = VJOBS[str(out)] = {"p": 0.0, "queued": True, "t": time.time()}
            threading.Thread(target=_vtranscode, args=(src, out, job), daemon=True).start()
    if not job:
        return None, {"ready": False, "p": 0.0}
    return None, {"ready": False, "p": round(job.get("p", 0), 3), "queued": job.get("queued", False), "err": job.get("err")}


def _img_preview(src):
    out = _cache(src, "img2560", "jpg")
    if not out.exists():
        subprocess.run([_tool("sips"), "-Z", "2560", "-s", "format", "jpeg", "-s", "formatOptions", "82", src, "--out", str(out)],
                       capture_output=True, timeout=120)
    return out.read_bytes()


def _img_fit(src, width):
    """图片按屏幕宽度给一份小的：返回 (类型, 内容)，None = 给原图就好（动图、矢量、本来就小、转了反而大）。
    转 JPEG（质量 82）；有透明的留 PNG，不然透明处会变底色。"""
    if not re.search(r"\.(png|jpe?g|webp)$", src, re.I) or not shutil.which("sips", path=TOOL_PATH):
        return None
    size = os.path.getsize(src)
    for ext, ct in (("jpg", "image/jpeg"), ("png", "image/png")):
        out = _cache(src, f"w{width}", ext)
        if out.exists():
            return ct, out.read_bytes()
    info = subprocess.run([_tool("sips"), "-g", "pixelWidth", "-g", "hasAlpha", src], capture_output=True, text=True, timeout=60).stdout
    m = re.search(r"pixelWidth: (\d+)", info)
    if not m or (int(m.group(1)) <= width and size <= 300 * 1024):
        return None
    alpha = "hasAlpha: yes" in info
    out = _cache(src, f"w{width}", "png" if alpha else "jpg")
    tmp = out.with_name(f"{out.stem}.part.{threading.get_ident()}{out.suffix}")
    cmd = [_tool("sips")] + ([] if alpha else ["-s", "format", "jpeg", "-s", "formatOptions", "82"])
    if int(m.group(1)) > width:
        cmd += ["--resampleWidth", str(width)]
    subprocess.run([*cmd, src, "--out", str(tmp)], capture_output=True, timeout=120)
    if not tmp.exists():
        return None
    data = tmp.read_bytes()
    if not data or len(data) >= size:
        tmp.unlink()
        return None
    os.replace(tmp, out)
    return ("image/png" if alpha else "image/jpeg"), data


def _pdf_pages(src):
    r = subprocess.run([_tool("pdfinfo"), src], capture_output=True, text=True, timeout=60)
    m = re.search(r"^Pages:\s+(\d+)", r.stdout, re.M)
    return int(m.group(1)) if m else 1


def _pdf_page(src, page, width):
    """一页出图。JPEG（质量 85）：图多的页 2000px 宽 PNG 约 3.8MB、JPEG 约 0.2MB（2026-12-07 实测），
    烂网络下 PNG 取到十几页后面就全空白（用户反馈）。"""
    out = _cache(src, f"p{page}w{width}q85", "jpg")
    if not out.exists():
        stem = str(out)[:-4]
        subprocess.run([_tool("pdftoppm"), "-f", str(page), "-l", str(page), "-singlefile", "-jpeg", "-jpegopt", "quality=85",
                        "-scale-to-x", str(width), "-scale-to-y", "-1", src, stem], capture_output=True, timeout=180)
    if not out.exists():
        raise RuntimeError("PDF 这一页出不来")
    return out.read_bytes()


def _log(line):
    from .live import _log as L
    L(line, "remote.log")


class Window:
    """文件、图片的流量窗口：已经发出、设备还没确认收到的，不超过 size。
    不限的话，慢网上几 MB 的文件全排在路上，终端按键、列表都得等它传完；限住了，它们最多等 size ÷ 带宽。
    size 按实测调：2 × 最近几秒最快的送达速度 × 往返时间。往返取两个里大的：设备用小消息量的（可能是换线路之前的旧值）；
    路上空了以后第一批块的送达时间 ÷ 1.5（没有排队，但带着传输时间，所以打个折）。
    没到顶时送达速度 ≈ size ÷ 往返，于是每趟翻倍，快的网很快涨上去，不拖慢下载。"""

    def __init__(self, clock=time.time):
        self.clock, self.cond = clock, threading.Condition()
        self.size, self.sent, self.acked, self.lost = WIN0, 0, 0, 0      # lost：认定丢了的，设备报的累计数里不会有它
        self.marks, self.rates, self.moved = collections.deque(), collections.deque(), clock()
        self.first = None                        # 路上空了以后，最快的一次送达用时

    def take(self, n, alive):
        """等到能再发 n 字节。alive() 变假（断线、不要了）就不等了，返回 False。"""
        with self.cond:
            while True:
                if not alive():
                    return False
                now, out = self.clock(), self.sent - self.acked
                if out < self.size:                       # 还没满就再放一块（最多超出一块）：要是非得整块放得下，窗口会卡在两块大小涨不上去
                    break
                if now - self.moved > WIN_STUCK:          # 确认丢了、或设备那头卡住：别永远停在这里
                    self._forgive()
                    continue
                self.cond.wait(0.5)
            if out <= 0:
                self.moved, self.first = now, None
            self.sent += n
            self.marks.append((self.sent, now, self.acked))
            return True

    def _forgive(self):
        self.lost += self.sent - self.acked
        self.acked, self.moved = self.sent, self.clock()
        self.marks.clear()

    def forgive(self):
        """有一条旁路断了：路上的不知道到了多少，都当丢了，别占着窗口。不记下 lost 的话，之后报的数永远追不上，窗口就一直是满的。"""
        with self.cond:
            self._forgive()
            self.cond.notify_all()

    def ack(self, got, rtt=None):
        with self.cond:
            now = self.clock()
            got += self.lost
            if got <= self.acked:
                return
            self.acked, self.moved, m = got, now, None
            self.sent = max(self.sent, got)
            while self.marks and self.marks[0][0] <= got:
                m = self.marks.popleft()
            if m and now > m[1]:
                took = now - m[1]
                self.rates.append((now, (got - m[2]) / took))       # 从发出它到现在，一共送到了多少
                while now - self.rates[0][0] > 5:
                    self.rates.popleft()
                best = max(r for _, r in self.rates)
                self.first = min(self.first or took, took)
                self.size = int(min(WIN_MAX, max(WIN_MIN, 2 * best * max(min(rtt or 0, took), self.first / 1.5))))
            self.cond.notify_all()

    def restart(self, got):
        """断线回来：路上的当都丢了，从设备说的数接着算。"""
        with self.cond:
            self.sent = self.acked = got
            self.lost = 0
            self.marks.clear()
            self.moved = self.clock()
            self.cond.notify_all()


class Lane:
    """下载用的一条旁路连接（/ws/mac-lane）：只发文件块。lock 管住「取序号 → 发出去」的先后。"""

    def __init__(self, no, ws):
        self.no, self.ws, self.lock, self.busy, self.used, self.alive = no, ws, threading.Lock(), 0, time.time(), True
        self.born = time.time()
        self.recent = collections.deque(maxlen=64)      # 最近经它发的请求 (会话, 编号, 状态, 头)：断了要告诉页面重来

    def close(self):
        self.alive = False
        self.ws.cut()


class Lanes:
    """单条 TCP 在长距离、有丢包的线路上跑不满（2026-12-19 实测 Mac 上行：1 条 0.2–0.6 MB/s，6 条 0.6–1.0）。
    有设备在取原件时开 LANES 条，闲 LANE_IDLE 秒关掉。开不成（旧中继、断网）就用主连接，过一会儿再试。"""

    def __init__(self, dial, on_dead=lambda lane: None):
        self.dial, self.on_dead, self.lock, self.all, self.opening, self.retry_at = dial, on_dead, threading.Lock(), {}, False, 0
        self.opened = threading.Event()

    def warm(self):
        """不够就在后台补开。页面来问文件信息（马上要下载）时先调一次。"""
        with self.lock:
            up = sum(x.alive for x in self.all.values())
            if up < LANES and not self.opening and time.time() >= self.retry_at:
                self.opening = True
                self.opened.clear()
                threading.Thread(target=self._open, daemon=True).start()
        return up

    def pick(self, wait=2.0):
        """给一条最闲的（busy 已加一，用完 done）；一条都没有就等它开好，开不成返回 None、用主连接。
        要等：不等的话最先要的几块（3MB）全排在主连接上，慢的线路要十来秒才轮到旁路（2026-12-20 整链路测出来的）。"""
        if not self.warm() and self.opening:
            self.opened.wait(wait)
        with self.lock:
            up = [x for x in self.all.values() if x.alive]
            if not up:
                return None
            x = min(up, key=lambda l: (l.busy, l.used))
            x.busy += 1
            x.used = time.time()
            return x

    def done(self, x):
        with self.lock:
            x.busy -= 1
            x.used = time.time()

    def _open(self):
        def one(no):
            try:
                ws = self.dial()
            except Exception as e:
                _log(f"lane {no} 没开成 {type(e).__name__}: {e}"[:120])
                self.retry_at = time.time() + LANE_RETRY
                return
            x = Lane(no, ws)
            with self.lock:
                self.all[no] = x
            self.opened.set()                                # 有一条就能先用
            threading.Thread(target=self._read, args=(x,), daemon=True).start()
            threading.Thread(target=self._beat, args=(x,), daemon=True).start()
        with self.lock:
            need = [n for n in range(1, LANES + 1) if not (self.all.get(n) and self.all[n].alive)]
        ts = [threading.Thread(target=one, args=(n,), daemon=True) for n in need]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.opening = False
        self.opened.set()
        _log(f"lanes open={sum(x.alive for x in self.all.values())}")

    def _read(self, x):
        try:
            while True:
                x.ws.recv()                              # 只有心跳的回应；断了、太久没动静会抛异常
        except Exception as e:
            idle, x.alive = not x.alive, False              # 闲了自己关的：alive 已经是假
            if not idle:
                _log(f"lane {x.no} down {type(e).__name__}: {e} lived={int(time.time() - x.born)}s"[:160])
            x.ws.close()
            self.on_dead(x)

    def _beat(self, x):
        while x.alive:                                       # 每 TICK 秒问一次：旁路只开着几十秒，断了要快点发现（主连接是 HEARTBEAT）
            time.sleep(TICK)
            if not x.busy and time.time() - x.used > LANE_IDLE:
                x.close()
            else:
                try:
                    x.ws.send("ping")
                except Exception:
                    x.alive = False


class Session:
    """一台设备上一个页面这一次连上：会话编号、两个方向的序号、接上的终端。同一台设备可以有几个（多个页面）。"""

    def __init__(self, d, dn, box, page=None, caps=()):
        self.caps = frozenset(x for x in caps if isinstance(x, str)) if isinstance(caps, (list, tuple)) else frozenset()
        self.full, self.missed = False, set()    # 在线列表推完整的一份；没订阅、断着的时候错过的变化
        self.told, self.told_seq = set(), 0      # 说过「变了」的、最后一次用的序号：页面回来时说没收到就补说
        self.d, self.dn, self.sn, self.box, self.page = d, dn, secrets.token_hex(8), box, page
        self.created = time.time()
        self.seq_in = self.seq_out = 0
        self.lane_seq = collections.Counter()    # 旁路连接各有各的递增序号（几条连接谁先到不一定，不能共用一个）
        self.attaches, self.live, self.live_sig, self.live_at = {}, False, None, 0
        self.offline = None                      # 断线的时间；None = 连着
        self.win = Window() if "ack" in self.caps else None      # 设备会报收到多少才限；旧页面不限
        self.cancelled = collections.deque(maxlen=200)           # 设备不要了的请求（划走的图、拖过去的视频段）
        self.lock = threading.Lock()

    def stop(self):
        for a in list(self.attaches.values()):
            a.stop()


class Attach(threading.Thread):
    """把一个包装（hub run）的输出转给网页终端（远程设备，或本机中台页面），它的输入、改大小转回包装。
    输出攒 25 毫秒或 32KB 发一次。emit(头, 正文) 发给那一端；done(自己) 在结束时调。"""

    def __init__(self, emit, pid, sock_path, size, done=None):
        super().__init__(daemon=True)
        self.emit, self.done, self.pid, self.path, self.size = emit, done, pid, sock_path, size
        self.sock, self.lock, self.alive = None, threading.Lock(), True
        self.last_seq = 0                        # 远程：最后一条输出用的序号，断线重连时据此看手机漏没漏

    def run(self):
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(5)
            s.connect(self.path)
            req = {"op": "attach"}
            if self.size:
                req["size"] = self.size
            s.sendall(json.dumps(req).encode() + b"\n")
            line = b""
            while not line.endswith(b"\n") and len(line) < 4096:
                ch = s.recv(1)
                if not ch:
                    raise EOFError
                line += ch
            head = json.loads(line)
            if head.get("ok") is not True:
                raise EOFError
            s.settimeout(None)
            self.sock = s
            self.emit({"t": "attached", "pid": self.pid, "rows": head.get("rows"),
                                          "cols": head.get("cols"), "agent": head.get("agent")})
            buf, deadline = bytearray(), None
            while self.alive:
                wait = None if deadline is None else max(0, deadline - time.time())
                r, _, _ = select.select([s], [], [], wait)
                if r:
                    typ, payload = remote.recv_frame(s)
                    if typ == b"O":
                        buf += payload
                        deadline = deadline or time.time() + 0.025
                    elif typ == b"Z":
                        self._flush(buf)
                        buf, deadline = bytearray(), None
                        self.emit({"t": "size", "pid": self.pid, **json.loads(payload)})
                    elif typ == b"X":
                        break
                if buf and (len(buf) >= 32768 or (deadline and time.time() >= deadline)):
                    self._flush(buf)
                    buf, deadline = bytearray(), None
            self._flush(buf)
        except Exception as e:
            if self.alive:                  # 主动断开（stop）时读到 EOF 是正常的，不记
                _log(f"attach error pid={self.pid} {type(e).__name__}")
        finally:
            self.alive = False
            try:
                self.emit({"t": "closed", "pid": self.pid})
            except Exception:
                pass
            if self.sock:
                try:
                    self.sock.close()
                except OSError:
                    pass
            if self.done:
                self.done(self)

    def _flush(self, buf):
        if buf:
            self.emit({"t": "out", "pid": self.pid}, bytes(buf))

    def _frame(self, typ, payload=b""):
        if self.sock and self.alive:
            with self.lock:
                try:
                    remote.send_frame(self.sock, typ, payload)
                except OSError:
                    self.alive = False

    def input(self, data):
        self._frame(b"I", data)

    def resize(self, size):
        self._frame(b"R", json.dumps(size).encode())

    def stop(self):
        self._frame(b"D")
        self.alive = False
        if self.sock:
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


class Relay:
    def __init__(self, live, transport=None, api=None, resolve=None):
        self.live = live
        self.api = api or self._local_api       # 测试时换成假的：api(方法, 路径, 正文) → (状态, 类型, 字节)
        self.resolve = resolve                  # (项目编号, 相对路径) → 本机文件路径或 None（server 给；规则同 8766 文件服务）
        self.pool = ThreadPoolExecutor(max_workers=6)
        self.bulk = ThreadPoolExecutor(max_workers=6)           # 文件、图片单独一池：等窗口时占着线程，不能把接口请求堵住
        self.dl = ThreadPoolExecutor(max_workers=8)             # 取原件单独一池：一个大文件同时要好几段，不占看图的名额
        self.lanes = Lanes(self._dial_lane, self._lane_dead)
        self.ws = None
        self.transport = transport          # 测试时换成假的：transport(bytes) 代替 ws.send
        self.state, self.err, self.since = "off", None, None
        self.sess, self.online, self.boxes = {}, set(), {}     # sess：会话编号 → Session
        self.tids = {}                                          # 设备 → {(pid, 文字编号)}：送到过的，重发时不再执行
        self.idem = {}                                          # 设备 → {操作编号: {"ev", "res", "at"}}：写操作断线重发时不再执行，回上次的结果
        self.boot = secrets.token_hex(6)                        # 这次启动的编号：重启后上面那份记录就没了，页面据此决定敢不敢自动补发
        self.rehello_at = {}                                    # 设备 → 上次发「请重新握手」的时间
        self.colo = None                                        # 中继告诉的 Cloudflare 节点（诊断用）
        self.push_devs, self.push_results, self.push_seq = set(), {}, 0     # 开了通知的设备；最近的发送结果
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.wake_push = threading.Event()
        self.awake = awake.Awake(self.want_awake)
        self.watch, self.watch_sig = {}, {}                     # 名字 → 取数函数（server 给）：内容变了就告诉开着的页面

    # ---------- 配置、设备 ----------
    @staticmethod
    def cfg():
        return _load(CFG, {})

    @staticmethod
    def devices():
        return _load(DEVS, {})

    def _box(self, key):
        b = self.boxes.get(key)
        if not b:
            b = self.boxes[key] = e2e.Box(key)
        return b

    # ---------- 待配对（2026-12-18） ----------
    # 一条待配对记录两个阶段：① 链接还没人用（有效到 exp，Mac 存着 tok，配对面板关了再开还能拿回链接）；
    # ② 有设备用链接连上了中继（linked），等它输远程密码：PAIR_LOGIN 内没输对就作废。两阶段都能在面板上作废 / 撤销。
    @staticmethod
    def _pending(r):
        return r.get("state") == "pending"

    @staticmethod
    def _deadline(r):
        return r["linked"] + PAIR_LOGIN if r.get("linked") else r.get("exp", 0)

    def _prune_pending(self, now=None):
        """过期的待配对：Mac 和中继两边都删（中继那边靠 revoke 指令）。"""
        now = now or time.time()
        for d, r in list(self.devices().items()):
            if self._pending(r) and self._deadline(r) < now:
                self._revoke(d, "pair-expired")

    def _mark_linked(self, d, at=None):
        """有设备用这条链接连上了中继：链接已用掉，不再留 tok。"""
        devs = self.devices()
        r = devs.get(d)
        if not r or not self._pending(r) or r.get("linked"):
            return
        r["linked"] = at or time.time()
        r.pop("tok", None)
        _save(DEVS, devs)
        _log(f"pair linked d={d}")

    def status(self):
        cfg, now = self.cfg(), time.time()
        self._prune_pending(now)
        devs = []
        for d, r in self.devices().items():
            row = {"d": d, "name": dname(r), "own": r.get("name"), "ua": r.get("ua"), "state": r.get("state"),
                   "created": r.get("created"), "paired": r.get("paired"), "seen": r.get("seen"),
                   "online": d in self.online, "logged_in": bool(r.get("ks")), "push": d in self.push_devs}
            if self._pending(r):
                row.update(linked=r.get("linked"), exp=self._deadline(r))
                if r.get("tok") and not r.get("linked") and cfg.get("url"):     # 只走本机接口 /api/relay，不在远程白名单里
                    row["url"] = f"{cfg['url']}/#pair={d}.{r['tok']}.{r['key']}.{cfg.get('pw_salt', '')}"
            devs.append(row)
        devs.sort(key=lambda x: x.get("paired") or x.get("created") or 0, reverse=True)
        return {"preview": preview_stats(), "configured": bool(cfg.get("url") and cfg.get("mac_token")), "enabled": bool(cfg.get("enabled")),
                "password": bool(cfg.get("pw_p")),
                "awake": {"can": bool(self.awake.exe), "set": bool(cfg.get("awake_ac", True)), "on": self.awake.on},
                "url": cfg.get("url"), "state": self.state, "error": self.err, "since": self.since, "devices": devs}

    def set_enabled(self, on):
        cfg = self.cfg()
        if not cfg.get("url"):
            raise RuntimeError("还没设置中继：先运行 hub relay setup <网址>")
        cfg["enabled"] = bool(on)
        _save(CFG, cfg)
        ws = self.ws
        if not on and ws:
            ws.cut()
        self.wake.set()
        self.awake.wake.set()
        return self.status()

    def want_awake(self):
        """接电源合盖不睡：远程开着、开关没关才挡（awake.py；只在接电源时生效）。"""
        cfg = self.cfg()
        return bool(cfg.get("enabled") and cfg.get("url") and cfg.get("awake_ac", True))

    def set_awake(self, on):
        cfg = self.cfg()
        cfg["awake_ac"] = bool(on)
        _save(CFG, cfg)
        self.awake.check()
        return self.status()

    def pair(self):
        cfg = self.cfg()
        if self.state != "online":
            raise RuntimeError(f"中继还没连上（{self.err or self.state}）")
        if not cfg.get("pw_p"):
            raise RuntimeError("先设远程密码：在 Mac 终端里运行 hub relay password")
        self._prune_pending()
        for k, v in list(self.devices().items()):            # 出新链接 = 之前没人用过的链接一律作废；已被打开、等输密码的不动
            if self._pending(v) and not v.get("linked"):
                self._revoke(k, "pair-replaced")
        d, tok, key = secrets.token_hex(8), secrets.token_urlsafe(32), os.urandom(32)
        now = time.time()
        devs = self.devices()
        devs[d] = {"key": e2e.b64u(key), "tok": tok, "state": "pending", "created": now, "exp": now + PAIR_TTL}
        _save(DEVS, devs)
        self._raw(frame({"ctl": "pair-offer", "d": d, "th": _sha(tok), "exp": int((now + PAIR_TTL) * 1000)}))
        _log(f"pair offer d={d}")
        return {"d": d, "url": f"{cfg['url']}/#pair={d}.{tok}.{e2e.b64u(key)}.{cfg['pw_salt']}", "exp": now + PAIR_TTL}

    def rename(self, d, name):
        """给设备起名（空 = 用回它自己报的名字）。"""
        devs = self.devices()
        if d not in devs:
            raise RuntimeError("没有这台设备")
        name = re.sub(r"\s+", " ", "".join(c for c in str(name or "") if c.isprintable())).strip()[:40]
        if name:
            devs[d]["alias"] = name
        else:
            devs[d].pop("alias", None)
        _save(DEVS, devs)
        return self.status()

    def revoke(self, d, why="revoke"):
        self._revoke(d, why)
        return self.status()

    def _revoke(self, d, why="revoke"):
        devs = self.devices()
        devs.pop(d, None)
        _save(DEVS, devs)
        self._drop_sessions(d)
        self.tids.pop(d, None)
        self.idem.pop(d, None)
        drop.drop_device(d)
        try:
            self._raw(frame({"ctl": "revoke", "d": d}))
        except Exception:
            pass
        _log(f"{why} d={d}")

    # ---------- 网页推送 ----------
    def push_targets(self):
        return {d: r for d, r in self.devices().items() if r.get("state") == "paired" and d in self.push_devs and r.get("key")}

    def push_ready(self):
        return self.state == "online" and bool(self.push_targets())

    def push(self, title, body, pid=None, kind=None, level="active", url=None, only=None, ttl=None):
        """把一条通知发给开了通知的设备（各用各的推送钥匙加密）。返回这次的编号；没有可发的设备返回 None。"""
        targets = self.push_targets()
        if only:
            targets = {d: r for d, r in targets.items() if d in only}
        if not targets or self.state != "online":
            return None
        self.push_seq += 1
        rid = f"p{self.push_seq}"
        note = {"title": str(title)[:120], "body": str(body or "")[:400], "tag": f"hub-{pid}" if pid else f"hub-{kind or 'note'}",
                "url": url or "/", "kind": kind, "ts": int(time.time())}
        pt = json.dumps(note, ensure_ascii=False, separators=(",", ":")).encode()
        msgs = [{"d": d, "data": e2e.b64u(push_box(e2e.unb64u(r["key"])).seal(b"push:" + d.encode(), pt)),
                 "topic": f"hub{pid}" if pid else None} for d, r in targets.items()]
        self._raw(frame({"ctl": "push", "id": rid, "msgs": msgs, "ttl": ttl or PUSH_TTL,
                         "urgency": "high" if level == "timeSensitive" else "normal", "sub": self.cfg().get("url")}))
        _log(f"push sent id={rid} devices={len(msgs)} kind={kind}")
        return rid

    def push_test(self, d=None, wait=10):
        """本机「发一条测试通知」：等中继报回推送服务的回应（201 = 收下了）。"""
        self.wake_push.clear()
        rid = self.push("数智中台 · 测试通知", "能看到这条，说明这台设备的通知通了", kind="test", only={d} if d else None)
        if not rid:
            raise RuntimeError("没有开了通知的设备（在设备上点顶栏的「通知」开启）" if self.state == "online" else "中继没连上")
        end = time.time() + wait
        while rid not in self.push_results and time.time() < end:
            self.wake_push.wait(0.2)
            self.wake_push.clear()
        res = self.push_results.pop(rid, None)
        names = self.devices()
        return {"ok": res is not None, "results": [{**r, "name": dname(names.get(r.get("d")) or {})} for r in res or []]}

    # ---------- 连接 ----------
    def start(self):
        threading.Thread(target=self._loop, daemon=True).start()
        threading.Thread(target=self._live_loop, daemon=True).start()
        self.awake.start()

    def _raw(self, data):
        if self.transport:
            return self.transport(data)
        ws = self.ws
        if not ws:
            raise RuntimeError("中继没连上")
        ws.send(data)

    def _dial_lane(self):
        cfg = self.cfg()
        if self.transport or self.state != "online":
            raise RuntimeError("中继没连上")
        url = cfg["url"].replace("https://", "wss://").replace("http://", "ws://") + "/ws/mac-lane"
        ws = wsclient.WS(url, {"Authorization": "Bearer " + cfg["mac_token"]}, timeout=10)
        ws.settimeout(LANE_DEAD)
        return ws

    def _lane_dead(self, lane):
        """一条旁路断了：刚经它发的几段可能丢在路上，让页面马上重取，不用等超时；占着的窗口放掉。已经收齐的页面不理会。"""
        now, wins = time.time(), {}
        for sess, rid, at, status, hdrs in list(lane.recent):
            if sess.win:
                wins[id(sess.win)] = sess.win
            if now - at < 60:
                self.send(sess, {"t": "http", "id": rid, "s": status, "h": hdrs, "part": 0, "end": True, "cut": 1})
        for w in wins.values():
            w.forgive()

    def _send_lane(self, sess, lane, head, body):
        """经旁路发一块；这条断了抛异常。序号按旁路各自递增，编号 ln 一起加密，页面按它分别防重放。"""
        with lane.lock:
            if not lane.alive:
                raise OSError("lane")
            sess.lane_seq[lane.no] += 1
            pt = e2e.pack({**head, "dn": sess.dn, "ln": lane.no, "seq": sess.lane_seq[lane.no]}, body)
            try:
                lane.ws.send(frame({"to": sess.d}, b"S" + sess.box.seal(b"m2d:" + sess.d.encode(), pt)))
            except Exception:
                lane.alive = False
                raise

    def _loop(self):
        fails = 0
        while True:
            cfg = self.cfg()
            if not (cfg.get("enabled") and cfg.get("url") and cfg.get("mac_token")):
                self.state, self.err = "off", None
                self.wake.wait(30)
                self.wake.clear()
                continue
            ws = None
            try:
                self.state = "connecting"
                url = cfg["url"].replace("https://", "wss://").replace("http://", "ws://") + "/ws/mac"
                ws = wsclient.WS(url, {"Authorization": "Bearer " + cfg["mac_token"]}, timeout=10)
                ws.settimeout(IDLE_DEAD)
                self.ws, self.state, self.err, self.since = ws, "online", None, time.time()
                _log("relay online")
                threading.Thread(target=self._heartbeat, args=(ws,), daemon=True).start()
                while True:
                    op, data = ws.recv()
                    if op == 2:
                        try:
                            self._on_frame(data)
                        except Exception as e:
                            _log(f"relay frame error {type(e).__name__}: {e}")
            except Exception as e:
                self.err = f"{type(e).__name__}: {e}"[:200]
                if self.ws is ws and ws and time.time() - self.since >= STABLE:
                    fails = 0
                lived = f" lived={int(time.time() - self.since)}s" if self.ws is ws and ws and self.since else ""
                _log(f"relay down {self.err}{lived}")
            finally:
                self.ws = None
                if ws:
                    ws.close()
                self._offline(self.sess.values())
                self.online.clear()
                self.state = "error" if self.err else "off"
            self.wake.wait(retry_wait(fails))
            self.wake.clear()
            fails += 1

    def _heartbeat(self, ws, sleep=time.sleep, clock=time.time):
        """定时发心跳；顺带看电脑是不是刚睡醒：用墙上时钟量「该睡 TICK 秒、实际过了多久」（睡眠时线程不走，墙上时钟照走）。"""
        last = 0
        while self.ws is ws:
            now = clock()
            if now - last >= HEARTBEAT or now < last:
                last = now
                try:
                    ws.send("ping")
                except Exception:
                    break
            sleep(TICK)
            late = clock() - now - TICK
            if late > WOKE and self.ws is ws:
                _log(f"relay woke late={int(late)}s → 重连")
                self.wake.set()                          # 不等重连间隔
                ws.cut()
                break

    def _on_frame(self, data):
        head, payload = parse(data)
        ctl = head.get("ctl")
        if ctl == "hello":
            self.colo = head.get("colo")
            _log(f"relay hello colo={self.colo}")
            self.online = set(head.get("online") or [])
            self.push_devs = set(head.get("push") or [])
            self._sync_linked(head.get("devices"))
        elif ctl == "devices":
            self._sync_linked(head.get("devices"))
        elif ctl == "push-devs":
            self.push_devs = set(head.get("push") or [])
        elif ctl == "push-result":
            res = [r for r in head.get("results") or [] if isinstance(r, dict)]
            if head.get("id"):
                self.push_results[head["id"]] = res
                self.wake_push.set()
            for r in res:
                _log(f"push result d={r.get('d')} status={r.get('status')} {str(r.get('detail') or '')[:120]}")
        elif ctl == "dev-online":
            self.online.add(head.get("d"))
            self._mark_linked(head.get("d"))
            _log(f"dev online d={head.get('d')}")
        elif ctl == "dev-offline":                  # 中继只在这台设备已经没有任何连接时才发
            d = head.get("d")
            self.online.discard(d)
            n = self._offline(self.sessions(d))
            _log(f"dev offline d={d} sessions={n}")
        elif head.get("from"):
            self._on_device(head["from"], payload)

    def _sync_linked(self, rows):
        """Mac 不在线时有设备用了链接：重连后按中继的设备表补记（用中继记下的连上时间）。"""
        for x in rows or []:
            if isinstance(x, dict) and x.get("state") == "paired" and x.get("d"):
                at = x.get("paired")
                self._mark_linked(x["d"], at / 1000 if isinstance(at, (int, float)) and at else None)

    # ---------- 设备消息 ----------
    def sessions(self, d):
        return sorted((s for s in self.sess.values() if s.d == d), key=lambda s: s.created)

    @staticmethod
    def _offline(sessions):
        """断线了：会话和终端接续先留着（RESUME_KEEP 秒），等那个页面连回来接着用。"""
        sessions = list(sessions)
        for s in sessions:
            s.offline = s.offline or time.time()
        return len(sessions)

    def _sweep(self, now=None):
        """断线太久没回来的：收掉会话，终端大小还给 Mac。"""
        now = now or time.time()
        for s in list(self.sess.values()):
            if s.offline and now - s.offline > RESUME_KEEP:
                self.sess.pop(s.sn, None)
                s.stop()
                _log(f"session gone d={s.d} 断线超过 {RESUME_KEEP} 秒")

    def _drop_sessions(self, d):
        gone = self.sessions(d)
        for s in gone:
            self.sess.pop(s.sn, None)
            s.stop()
        return len(gone)

    def send(self, sess, head, body=b""):
        """发给某个会话（某台设备上的某个页面），返回用掉的序号。会话已经不在（被替换、断线太久）就不发；
        断线保留期间不发也不存，但序号照走：页面回来时对一下序号就知道漏没漏。"""
        if self.sess.get(sess.sn) is not sess:
            return None
        d = sess.d
        with sess.lock:
            sess.seq_out += 1
            if not sess.offline:
                pt = e2e.pack({**head, "dn": sess.dn, "seq": sess.seq_out}, body)
                try:
                    self._raw(frame({"to": d}, b"S" + sess.box.seal(b"m2d:" + d.encode(), pt)))
                except (RuntimeError, OSError):      # 中继刚断：同断线处理
                    pass
            return sess.seq_out

    def _notice(self, d, obj):
        """明文提示（不含内容）：密码错还剩几次、会话过期、没设密码。设备只当提示看。"""
        self._raw(frame({"to": d}, b"X" + json.dumps(obj).encode()))

    def _on_device(self, d, payload):
        devs = self.devices()
        rec = devs.get(d)
        if not rec or len(payload) < 2:
            return
        mode, env = payload[:1], payload[1:]
        if mode == b"P":
            return self._login(d, rec, devs, env)
        if mode != b"S":
            return
        now, ks = time.time(), rec.get("ks")
        if ks and (now - (rec.get("ks_used") or 0) > KS_IDLE or now - (rec.get("ks_issued") or 0) > KS_MAX):
            for k in ("ks", "ks_issued", "ks_used"):
                rec.pop(k, None)
            _save(DEVS, devs)
            _log(f"session expired d={d}")
            ks = None
        if not ks:
            return self._notice(d, {"t": "expired"})
        box = self._box(e2e.unb64u(ks))
        try:
            head, body = e2e.unpack(box.open(b"d2m:" + d.encode(), env))
        except e2e.BadMessage:
            return self._notice(d, {"t": "expired"})       # 旧会话钥匙（改过密码、重新登录过）
        t = head.get("t")
        if t == "hello":
            return self._hello(d, rec, devs, head, box)
        sess = self.sess.get(head.get("sn"))
        seq = head.get("seq")
        if not sess or sess.d != d:
            # 这个会话 Mac 这边已经没有了（Mac 重连过、被别的页面挤掉……）：明文提示它重新握手（X 模式，同 expired；
            # 页面发来的消息不带 dn，加密回复过不了页面的 dn 校验）。被伪造也只多一次重连。同一台设备限频。
            now = time.time()
            if t == "resume" or now - self.rehello_at.get(d, 0) >= REHELLO_GAP:      # 想接着用但会话没了：每次都得告诉它
                self.rehello_at[d] = now
                self._notice(d, {"t": "rehello", "sn": str(head.get("sn") or "")[:32]})
                return _log(f"drop d={d} t={t} 没有这个会话 → rehello")
            return _log(f"drop d={d} t={t} 没有这个会话")
        if not isinstance(seq, int) or seq <= sess.seq_in:
            return _log(f"drop d={d} t={t} 序号不对")
        sess.seq_in = seq
        sess.offline = None                                  # 收到它的消息 = 连着
        if time.time() - (rec.get("seen") or 0) > 60:
            rec["seen"] = rec["ks_used"] = time.time()
            _save(DEVS, devs)
        name = dname(rec) or d
        pid = head.get("pid")
        if t == "ping":                                      # 页面问「Mac 还在吗」：中继自己回的心跳测不到 Mac 这一段
            return self.send(sess, {"t": "pong", "n": head.get("n")})
        if t == "ack":                                       # 文件收到多少了（这个会话累计）
            if sess.win and isinstance(head.get("got"), int):
                rt = head.get("rt")
                sess.win.ack(head["got"], rt / 1000 if isinstance(rt, (int, float)) and rt > 0 else None)
            return None
        if t == "cancel":
            return sess.cancelled.append(head.get("id"))
        if t == "resume":                                    # 断线回来接着用：告诉它哪些终端还接着、哪些漏了输出要重新接
            got = head.get("got") if isinstance(head.get("got"), int) else -1
            if sess.win and isinstance(head.get("rb"), int):
                sess.win.restart(head["rb"])
            att = {p: a for p, a in sess.attaches.items() if a.alive}
            lost = [p for p, a in att.items() if a.last_seq > got]
            sess.live_sig, sess.live_at = None, 0
            if sess.told_seq > got:                          # 连接假死时说的，它没收到
                sess.missed |= sess.told
            sess.told = set()
            self.pool.submit(self._missed, sess)
            _log(f"resume d={d} name={name!r} attached={len(att)} lost={len(lost)}")
            return self.send(sess, {"t": "resumed", "n": head.get("n"), "attached": [p for p in att if p not in lost]})
        if t == "live":
            sess.live, sess.live_sig, sess.full = bool(head.get("sub", True)), None, bool(head.get("full"))
            if sess.live:
                self._push_live(sess, force=True)
                self._missed(sess)
        elif t == "attach":
            run = self.live.run_of(pid)
            if not run:
                _log(f"attach via=relay:{name} pid={pid} 不在可遥控的名单里")
                return self.send(sess, {"t": "error", "pid": pid, "msg": "这个终端不是经 hub run 启动的，或已经关了"})
            if (run.get("proto") or 1) < remote.PROTO:      # 网页终端上线前启动的旧包装：退回快照
                return self.send(sess, {"t": "old", "pid": pid})
            old = sess.attaches.pop(pid, None)
            if old:
                old.emit = lambda h, b=b"": None             # 旧的不再出声；等新的接上再断开，终端大小就不会来回变（agy 一变大小就整段重印）
            a = sess.attaches[pid] = Attach(None, pid, run["sock"], head.get("size"),
                                            done=lambda x, s=sess, p=pid: s.attaches.pop(p, None) if s.attaches.get(p) is x else None)

            def emit(h, b=b"", s=sess, a=a):
                a.last_seq = self.send(s, h, b) or a.last_seq
                if old and h.get("t") in ("attached", "closed"):
                    old.stop()
            a.emit = emit
            a.start()
            self.live.mark_seen(pid)
            _log(f"attach via=relay:{name} pid={pid}")
        elif t == "input":
            a = sess.attaches.get(pid)
            if a and body and len(body) <= INPUT_MAX:
                a.input(body)
        elif t == "resize":
            a = sess.attaches.get(pid)
            if a:
                a.resize(head.get("size"))
        elif t == "detach":                                  # 页面主动关掉终端（断线不会发这条）
            a = sess.attaches.pop(pid, None)
            if a:
                a.stop()
            self.live.mark_seen(pid)
        elif t == "http":
            rid, m, p = head.get("id"), str(head.get("m") or "GET"), str(head.get("p") or "")
            if not allowed(m, p):
                _log(f"http deny via=relay:{name} {m} {p.split('?')[0]}")
                return self.send(sess, {"t": "http", "id": rid, "s": 403, "h": {"ct": "application/json"}, "part": 0, "end": True},
                                 json.dumps({"error": "远程不能做这个操作（只能在 Mac 本机）"}, ensure_ascii=False).encode())
            pool = self.dl if p.startswith("/f/") and "orig=1" in p and (head.get("h") or {}).get("range") else self.bulk if BULK.match(p) else self.pool
            pool.submit(self._http, sess, name, rid, m, p, head.get("h") or {}, body)
        elif t == "screen":                                  # 快照：Terminal 窗口此刻的文字（旧包装用）
            s = self.live.screen(pid) if isinstance(pid, int) else None
            self.live.mark_seen(pid)
            self.send(sess, {"t": "screen", "pid": pid, "ok": bool(s and s.get("ok")), "text": (s or {}).get("text", "")})
        elif t == "text" and (pid, str(head.get("tid") or "")[:40]) in self.tids.get(d, {}):
            # 同一段又发来一次（回执丢了，页面重连后自动补发 / 用户原样再点发送）：不再执行，只补回执（2026-12-16）
            _log(f"text dup via=relay:{name} pid={pid}")
            self.send(sess, {"t": "sent", "pid": pid, "ok": True, "dup": True, "tid": str(head["tid"])[:40]})
        elif t in ("keys", "text"):
            res = self.live.send(pid if isinstance(pid, int) else 0, keys=head.get("keys") if t == "keys" else None,
                                 text=head.get("text") if t == "text" else None, submit=bool(head.get("submit")),
                                 via=f"relay:{name}")
            tid = head.get("tid")                              # 页面给这段文字的编号：回执带回去，页面才知道哪段送到了（2026-12-07）
            if t == "text" and tid and res.get("ok"):          # 按设备记，不按会话：断线重连会换会话
                seen = self.tids.setdefault(d, {})
                seen[(pid, str(tid)[:40])] = True
                while len(seen) > TID_MAX:
                    seen.pop(next(iter(seen)))
            self.send(sess, {"t": "sent", "pid": pid, "ok": bool(res.get("ok")), "error": res.get("error"),
                          **({"tid": str(tid)[:40]} if tid else {})})

    def _login(self, d, rec, devs, env):
        """用远程密码登录：解得开 = 密码对 → 发会话钥匙；解不开记一次错，连错 MAX_FAILS 次锁死。"""
        cfg = self.cfg()
        if not cfg.get("pw_p"):
            return self._notice(d, {"t": "nopw"})
        if self._pending(rec) and self._deadline(rec) < time.time():     # 链接过期 / 打开后太久没输对密码
            return self._revoke(d, "pair-expired")                     # 中继随即断开它（4003），页面提示要重新配对
        box = e2e.Box(kpw(e2e.unb64u(rec["key"]), bytes.fromhex(cfg["pw_p"])))
        rec["seen"] = time.time()
        try:
            head, _ = e2e.unpack(box.open(b"d2m:" + d.encode(), env))
        except e2e.BadMessage:
            rec["fails"] = (rec.get("fails") or 0) + 1
            _save(DEVS, devs)
            left = MAX_FAILS - rec["fails"]
            _log(f"badpw d={d} left={left}")
            if left > 0:
                return self._notice(d, {"t": "badpw", "left": left})
            self._notice(d, {"t": "locked"})
            self.revoke(d, "locked")
            try:
                self.live.sys.notify("远程设备已锁定", f"{rec.get('name') or '一台设备'} 连续 {MAX_FAILS} 次输错远程密码，已撤销；"
                                     "要用得在这台 Mac 上重新配对", "Funk", True, ident=f"hub-lock-{d}")
            except Exception:
                pass
            return
        if head.get("t") != "login":
            return
        now, ks = time.time(), os.urandom(32)
        first = rec.get("state") != "paired" or not rec.get("paired")
        rec.update(fails=0, ks=e2e.b64u(ks), ks_issued=now, ks_used=now, state="paired", seen=now,
                   name=str(head.get("name") or rec.get("name") or "")[:40] or None, ua=str(head.get("ua") or "")[:160] or None)
        self._drop_sessions(d)                               # 换了会话钥匙：旧钥匙的会话不能再接着用
        rec.setdefault("paired", now)
        for k in ("exp", "tok", "linked"):
            rec.pop(k, None)
        _save(DEVS, devs)
        reply = e2e.pack({"t": "login", "dn": str(head.get("dn") or "")[:64], "ks": e2e.b64u(ks)})
        self._raw(frame({"to": d}, b"P" + box.seal(b"m2d:" + d.encode(), reply)))
        _log(f"login d={d} name={rec.get('name')!r} first={first}")
        if first:
            try:
                self.live.sys.notify("新设备已配对", f"{rec.get('name') or '一台设备'} 现在可以远程使用这台 Mac 上的中台",
                                     "Glass", True, ident=f"hub-pair-{d}")
            except Exception:
                pass

    def _hello(self, d, rec, devs, head, box):
        page = str(head.get("p") or "")[:40] or None
        mine = self.sessions(d)
        old = [s for s in mine if page and s.page == page]           # 同一页面重新握手：替换它自己的旧会话
        rest = [s for s in mine if s not in old]
        old += rest[:max(0, len(rest) - (SESS_MAX - 1))]             # 其他页面最多留 SESS_MAX - 1 个，淘汰最旧的
        for s in old:
            self.sess.pop(s.sn, None)
            s.stop()
        sess = Session(d, str(head.get("dn") or "")[:64], box, page, head.get("caps") or ())
        self.sess[sess.sn] = sess
        now = time.time()
        rec.update(seen=now, ks_used=now)
        _save(DEVS, devs)
        self.send(sess, {"t": "hello", "sn": sess.sn, "mac": socket.gethostname().split(".")[0],
                      "caps": ["tid", "ping", "resume", "idem", "push"], "boot": self.boot,
                      "ks_until": min(now + KS_IDLE, (rec.get("ks_issued") or now) + KS_MAX)})
        _log(f"hello d={d} name={rec.get('name')!r} sessions={len(self.sessions(d))}")

    # ---------- 加密通道：中台接口和项目文件 ----------
    @staticmethod
    def _local_api(method, path, body):
        req = urllib.request.Request(f"http://127.0.0.1:{config.PORT}{path}", data=body if method == "POST" else None,
                                     method=method, headers={"Host": f"127.0.0.1:{config.PORT}", "X-Hub": "1", "X-Hub-Remote": "1",
                                                             "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, r.headers.get("Content-Type") or "application/octet-stream", r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers.get("Content-Type") or "application/json", e.read()

    def _once(self, d, key, run):
        """写操作带操作编号：同一台设备、同一个编号只执行一次。断线后页面重发时回上次的结果；上次的还在跑就等它跑完。"""
        with self.lock:
            box, now = self.idem.setdefault(d, {}), time.time()
            for k in [k for k, v in box.items() if v["ev"].is_set() and now - v["at"] > IDEM_KEEP]:
                box.pop(k)
            ent = box.get(key)
            first = ent is None
            if first:
                ent = box[key] = {"ev": threading.Event(), "res": None, "at": now}
                while len(box) > IDEM_MAX:
                    box.pop(next(iter(box)))
        if first:
            try:
                st, hdrs, data = run()
                ent["res"] = (st, hdrs, data) if len(data) <= IDEM_BODY else (st, {"ct": "application/json"}, b'{"ok": true, "dup": true}')
                return st, hdrs, data
            finally:
                ent["ev"].set()
        _log(f"http dup d={d}")
        ent["ev"].wait(60)
        return ent["res"] or (504, {"ct": "application/json"}, '{"error": "上一次还没做完，稍后看看结果"}'.encode())

    def _http(self, sess, name, rid, method, path, hin, body):
        key = str(hin.get("idem") or "")[:40]
        run = lambda: self._answer(sess.d, name, method, path, hin, body)      # noqa: E731
        status, hdrs, data = self._once(sess.d, key, run) if method == "POST" and key and not path.startswith("/api/upload/part?") else run()      # 文件块按位置写，重来一次也一样；不占操作编号的名额
        z = {}
        if path.startswith("/api/") and not path.startswith("/api/speedtest") and re.match(r"application/json|text/", hdrs.get("ct") or ""):
            z, data = squeeze(sess, data)
        hdrs = {**hdrs, **z, "len": len(data)}            # 正文总长：手机边收边播时要先知道
        big = bool(BULK.match(path))
        win, size = sess.win if big and not path.startswith("/api/speedtest") else None, BULK_PART if big else PART       # 测速要测满，不限
        n = max(1, -(-len(data) // size))
        alive = lambda: not sess.offline and self.sess.get(sess.sn) is sess and rid not in sess.cancelled      # noqa: E731
        lane = self.lanes.pick() if win and status == 206 and "lane" in sess.caps and "orig=1" in path else None
        if lane:
            lane.recent.append((sess, rid, time.time(), status, hdrs))
        try:
            for i in range(n):
                chunk = data[i * size:(i + 1) * size]
                if i and not alive():                         # 传到一半断了（手机会重新要）、或不要了：别再发
                    break
                if win and chunk and not win.take(len(chunk), alive):
                    break
                h = {"t": "http", "id": rid, "s": status, "h": hdrs, "part": i, "end": i == n - 1, **({"q": 1} if win else {})}
                if not lane:
                    self.send(sess, h, chunk)
                    continue
                try:
                    self._send_lane(sess, lane, h, chunk)
                except Exception:                             # 这条旁路断了：路上的可能丢了几块，接不上，告诉页面这一段重来
                    self.send(sess, {**h, "end": True, "cut": 1, "q": 0})
                    break
        finally:
            if lane:
                self.lanes.done(lane)

    def _answer(self, d, name, method, path, hin, body):
        try:
            if path.startswith("/api/speedtest"):        # 测速：下行回随机字节（不可压缩），上行报收到多少
                qs = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)
                if method == "POST":
                    status, hdrs, data = 200, {"ct": "application/json"}, json.dumps({"got": len(body or b"")}).encode()
                else:
                    n = max(0, min(int((qs.get("n") or ["0"])[0] or 0), SPEED_MAX))
                    status, hdrs, data = 200, {"ct": "application/octet-stream"}, os.urandom(n)
            elif re.match(r"/api/drop(/|\?|$)", path):     # 发到我的设备：只给这台设备自己的（d 来自加密会话）
                status, hdrs, data = self._drop(d, method, path, hin, body)
                if method != "GET":
                    _log(f"http via=relay:{name} {method} {path.split('?')[0]} {status}")
            elif path.startswith("/f/"):
                status, hdrs, data = self._file(path, hin)
                rg = hin.get("range") or ""
                if (hin.get("orig") or "orig=1" in path) and (not rg or rg.startswith("bytes=0-")):   # 分块取原件：只在第一块记一笔
                    _log(f"file orig via=relay:{name} {len(data)} 字节")
            else:
                if path.startswith("/api/fs/stat?") and not self.transport:
                    self.lanes.warm()
                status, ct, data = self.api(method, path, body or None)
                if path.startswith("/api/fs/hash?") and "&i=0&" in path:         # 下完了来核对：和「file orig」对着看就知道用了多久
                    m = re.search(rb'"v": "\d+-(\d+)"', data or b"")
                    _log(f"file check via=relay:{name} {status} 共 {int(m[1]) / 1048576 if m else 0:.1f}MB")
                hdrs = {"ct": ct}
                if path == "/api/files" and status == 200:
                    data = b'{"base": "/f/"}'           # 远程：项目文件也走加密通道
                if method != "GET" and not (status == 200 and path.startswith("/api/upload/part?")):      # 一个大文件上千块，成功的不逐块记
                    _log(f"http via=relay:{name} {method} {path.split('?')[0]} {status}")
        except Exception as e:
            status, hdrs = 502, {"ct": "application/json"}
            msg = str(e) if isinstance(e, RuntimeError) else type(e).__name__
            data = json.dumps({"error": f"Mac 上出错：{msg}"}, ensure_ascii=False).encode()
            _log(f"http error via=relay:{name} {path.split('?')[0]} {msg}")
        return status, hdrs, data

    @staticmethod
    def _drop(d, method, path, hin, body):
        """/api/drop 列表；/api/drop/file/<编号>/<第几个>/<文件名>[?w=宽] 取文件（可按片段）；POST seen、del。"""
        js = {"ct": "application/json"}
        out = lambda st, o: (st, js, json.dumps(o, ensure_ascii=False).encode())      # noqa: E731
        p, _, qs = path.partition("?")
        if method == "POST":
            iid = json.loads(body or b"{}").get("id")
            ok = drop.seen(d, iid) if p == "/api/drop/seen" else drop.delete(iid, d)
            return out(200 if ok else 404, {"ok": True} if ok else {"error": "已经过期或删掉了"})
        if p == "/api/drop":
            return out(200, {"on": True, "items": drop.for_device(d)})
        m = re.match(r"/api/drop/file/([0-9a-f]{16})/(\d{1,3})(/|$)", p)
        f = m and drop.file(d, m[1], int(m[2]))
        if not f:
            return out(404, {"error": "已经过期或删掉了，请在 Mac 上重新发"})
        w = (urllib.parse.parse_qs(qs).get("w") or [""])[0]
        if w.isdigit():
            b = drop.preview(f, min(2048, max(160, int(w))))
            return (200, {"ct": b[0]}, b[1]) if b else out(415, {"error": "这张图预览不了，可以下载"})
        size = os.path.getsize(f)
        ct = mimetypes.guess_type(f)[0] or ""
        if not re.match(r"(image/(?!svg)|video/|audio/|application/(pdf|zip)$)", ct):      # 其余一律当普通文件下载，不让浏览器当网页打开
            ct = "application/octet-stream"
        start, end, rng = 0, size - 1, re.match(r"bytes=(\d+)-(\d*)$", hin.get("range") or "")
        if rng:
            start = int(rng[1])
            end = min(int(rng[2]) if rng[2] else size - 1, size - 1, start + RANGE_CAP - 1)
        elif size > SMALL:
            return out(413, {"error": "文件太大，要分段取"})
        with open(f, "rb") as fh:
            fh.seek(start)
            data = fh.read(max(0, end - start + 1))
        if end >= size - 1:
            drop.got(d, m[1], int(m[2]))
        if rng and size:
            return 206, {"ct": ct, "range": f"bytes {start}-{end}/{size}", "size": size}, data
        return 200, {"ct": ct, "size": size}, data

    def _file(self, path, hin):
        """/f/<项目>/<相对路径>?page=N | pages=1 | orig=1 —— 按 10MB 规则给原件、预览、PDF 页图或视频片段。"""
        from . import items as hitems
        raw, _, qs = path[3:].partition("?")
        pid, _, rel = raw.partition("/")
        q = urllib.parse.parse_qs(qs)
        pack = {"pack": True} if q.get("pack") and q.get("orig") else {}         # 网页成果取原件：连同素材的 zip
        f = self.resolve(pid, urllib.parse.unquote(rel), **pack) if self.resolve else None
        if not f or not os.path.isfile(f):
            return 404, {"ct": "application/json"}, b'{"error": "not found"}'
        size, kind = os.path.getsize(f), hitems.kind_of(f)
        ct = mimetypes.guess_type(f)[0] or "application/octet-stream"
        if kind == "pdf" and q.get("pages"):
            v = f"{int(os.path.getmtime(f))}-{size}"     # 版本：页图地址带上它，浏览器缓存才不会拿旧页冒充改过的 PDF（2026-12-07）
            return 200, {"ct": "application/json"}, json.dumps({"pages": _pdf_pages(f), "size": size, "v": v}).encode()
        if kind == "pdf" and q.get("page"):
            w = min(3000, max(400, int((q.get("w") or ["1600"])[0])))
            return 200, {"ct": "image/jpeg"}, _pdf_page(f, int(q["page"][0]), w)
        if kind == "video" and not q.get("orig"):
            if q.get("vprep"):                           # 页面问：预览版好了没（小视频直接放原片）
                if size <= VIDEO_PV_MIN:
                    return 200, {"ct": "application/json"}, json.dumps({"small": True, "size": size}).encode()
                _, st = video_preview(f)
                return 200, {"ct": "application/json"}, json.dumps({**st, "size": size}, ensure_ascii=False).encode()
            if q.get("pv") and size > VIDEO_PV_MIN:
                pv, _ = video_preview(f, start=False)
                if not pv:
                    return 409, {"ct": "application/json"}, b'{"error": "preview not ready"}'
                f, size, ct = str(pv), os.path.getsize(pv), "video/mp4"
        if kind == "image" and (q.get("w") or [""])[0].isdigit():              # 先给屏幕够用的大小，点「原尺寸」再取原图
            r = _img_fit(f, min(2048, max(320, int(q["w"][0]))))
            if r:
                return 200, {"ct": r[0], "size": size, "preview": 1}, r[1]
        rng = hin.get("range")
        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)", rng)
            if m and m.group(1):
                start = int(m.group(1))
                end = min(int(m.group(2)) if m.group(2) else size - 1, size - 1, start + RANGE_CAP - 1)
                with open(f, "rb") as fh:
                    fh.seek(start)
                    data = fh.read(max(0, end - start + 1))
                return 206, {"ct": ct, "range": f"bytes {start}-{end}/{size}", "size": size}, data
        orig = bool(q.get("orig"))
        if size <= SMALL or (orig and size <= ORIG_MAX):
            with open(f, "rb") as fh:
                return 200, {"ct": ct, "size": size, **({"dl": os.path.basename(f)} if orig else {})}, fh.read()
        if kind == "image" and not orig:
            return 200, {"ct": "image/jpeg", "size": size, "preview": 1}, _img_preview(f)
        return 413, {"ct": "application/json", "size": size}, json.dumps(
            {"big": True, "size": size, "error": "文件太大" + ("（超过取原件上限）" if orig else "")}, ensure_ascii=False).encode()

    # ---------- 在线列表 ----------
    def snapshot(self):
        out = []
        for e in self.live.entries:
            out.append({k: e.get(k) for k in ("pid", "agent", "state", "guess", "project", "title", "since", "last_reply",
                                               "ttl_min", "ctx", "tool", "remote")}
                       | {"where": e.get("project") or os.path.basename(e.get("cwd") or "") or None})
        return out

    def _push_live(self, sess, force=False):
        if sess.full:                                        # 和 /api/live 同一份内容，变了才推（原来页面每 3 秒问一次，90 秒里真变的只有两三次）
            snap = self.live.snapshot()
            sig = json.dumps(steady(snap), ensure_ascii=False, sort_keys=True)
            if force or sig != sess.live_sig:
                sess.live_sig, sess.live_at = sig, time.time()
                z, data = squeeze(sess, json.dumps(snap, ensure_ascii=False).encode())
                self.send(sess, {"t": "live", "full": 1, **z}, data)
            return
        agents = self.snapshot()
        sig = json.dumps([[a["pid"], a["state"], a["title"], a["remote"], a["tool"]] for a in agents], ensure_ascii=False)
        if force or sig != sess.live_sig or time.time() - sess.live_at > 30:
            sess.live_sig, sess.live_at = sig, time.time()
            self.send(sess, {"t": "live", "agents": agents, "now": time.time()})

    def _missed(self, sess):
        """没订阅、断着的时候变过的，回来补说一声。"""
        what, sess.missed = sorted(sess.missed), set()
        if what:
            sess.told.update(what)
            sess.told_seq = self.send(sess, {"t": "changed", "what": what}) or sess.told_seq

    def check_changed(self):
        """总览、传送门变了没有；变了告诉开着的页面（只说哪一样变了，内容由页面自己来取）。没有页面开着就不看。"""
        if not any(s.live and not s.offline for s in list(self.sess.values())):
            return []
        what = []
        for name, fn in self.watch.items():
            sig = hashlib.sha256(json.dumps(steady(fn()), ensure_ascii=False, sort_keys=True, default=str).encode()).digest()
            if self.watch_sig.get(name) not in (None, sig):
                what.append(name)
            self.watch_sig[name] = sig
        for s in list(self.sess.values()) if what else []:
            s.missed.update(what)
            if s.live and not s.offline:
                self._missed(s)
        return what

    def _live_loop(self):
        checked = 0
        while True:
            time.sleep(LIVE_PUSH)
            self._sweep()
            if time.time() - checked >= WATCH_GAP:
                checked = time.time()
                try:
                    self.check_changed()
                except Exception as e:
                    _log(f"watch error {type(e).__name__}")
            for s in list(self.sess.values()):
                if s.live and not s.offline:
                    try:
                        self._push_live(s)
                    except Exception:
                        pass
