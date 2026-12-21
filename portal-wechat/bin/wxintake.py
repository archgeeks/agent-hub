#!/usr/bin/env python3
"""wechat-intake 收件层：微信 ClawBot（iLink 协议）长轮询 → ~/WeChatInbox/。

只做三件事：长轮询收消息、媒体下载解密落盘、发确定性回执。
不调用任何模型，不做内容理解，不开监听端口。

依赖：Python 标准库 + 系统自带 /usr/bin/openssl（AES-128-ECB 解密）
      + /usr/bin/security（钥匙串）+ /usr/bin/swift（仅登录时生成二维码）。

协议事实参照腾讯官方 @tencent-weixin/openclaw-weixin 2.4.10（MIT），
见 docs/protocol-notes.md。本文件为独立重写，未复制其代码。

用法：
  wxintake.py login     扫码绑定（二维码 PNG 会自动打开）
  wxintake.py run       前台运行守护循环
  wxintake.py status    打印健康状态
  wxintake.py logout    删除钥匙串中的凭据
  wxintake.py send <文件…> [--note 说明] [--project 项目] [--agent 来源]
                        把文件投进出件箱，由传送门排队发到用户微信（不接触凭据）
  wxintake.py pull [--project 目录] [--batch 批次号…]
                        把属于该项目的未处理批次原件复制到 项目/input/wechat/<批次>/
  wxintake.py done <批次号…>      清单经用户确认、写入项目文档后，标记批次已处理
  wxintake.py skip <批次号…>      忽略（测试、无关）：不再出现在任何地方，文件保留
  wxintake.py assign <批次号> --project 目录   把未归类批次归给某个项目（之后该项目 pull 时复制）
  wxintake.py refetch <批次号>    把这批里下载失败的重新下（微信的链接隔一天仍有效，再久没试过）
  wxintake.py archive             把已处理 / 已忽略超过 30 天的批次移进 _归档/（守护进程每小时自动做）
  wxintake.py install | uninstall 装成 / 卸载开机常驻服务（launchd）
"""

from __future__ import annotations

import base64
import collections
import datetime as dt
import fcntl
import hashlib
import http.client
import json
import os
import random
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

VERSION = "0.1.0"
REF_PLUGIN_VERSION = "2.4.10"  # 协议参照版本，升级须审 diff 并经用户同意
_maj, _min, _pat = (int(x) for x in REF_PLUGIN_VERSION.split("."))
ILINK_APP_ID = "bot"
ILINK_CLIENT_VERSION = str((_maj << 16) | (_min << 8) | _pat)
BOT_AGENT = f"WeChatIntake/{VERSION}"
BOT_TYPE = "3"

API_BASE_DEFAULT = "https://ilinkai.weixin.qq.com"
CDN_BASE_DEFAULT = "https://novac2c.cdn.weixin.qq.com/c2c"
ALLOWED_HOST_SUFFIX = ".weixin.qq.com"  # 外连域名白名单：iLink 网关与微信 CDN

KEYCHAIN_SERVICE = "wechat-intake.ilink-bot-token"
KEYCHAIN_CTX_SERVICE = "wechat-intake.context-token"  # 回复凭证（24 小时窗口）
HOME = os.path.expanduser("~")
INBOX = os.environ.get("WXINTAKE_INBOX") or os.path.join(HOME, "WeChatInbox")
STATE_DIR = os.environ.get("WXINTAKE_STATE") or os.path.join(
    HOME, "Library", "Application Support", "WeChatIntake")
STATE_FILE = os.path.join(STATE_DIR, "state.json")
LOG_FILE = os.path.join(STATE_DIR, "intake.log")
LOCK_FILE = os.path.join(STATE_DIR, "run.lock")
QR_PNG = os.path.join(STATE_DIR, "login-qr.png")
VERIFY_CODE_FILE = os.path.join(STATE_DIR, "verify_code")
OUTBOX_DIR = os.path.join(STATE_DIR, "outbox")
OUTBOX_FAILED_DIR = os.path.join(STATE_DIR, "outbox-failed")
DOWNLOAD_DIR = os.path.join(STATE_DIR, "downloads")  # 大文件后台下载：每个一份 job.json、下到哪了、密文
LEDGER_FILE = os.path.join(INBOX, "ledger.jsonl")
INDEX_LOCK = os.path.join(INBOX, ".index.lock")
STATUS_FILE = os.path.join(STATE_DIR, "status.json")  # 给中台读的公开状态，不含凭据
LAUNCHD_LABEL = "com.agents.wechat-portal"
LAUNCHD_PLIST = os.path.join(HOME, "Library", "LaunchAgents", f"{LAUNCHD_LABEL}.plist")
PROJECTS_ROOT = os.environ.get("WXINTAKE_PROJECTS") or os.path.join(HOME, "Projects")
UNMATCHED_DAYS = 7     # 未归类批次超过这么多天没人认领，pull 不再提起
ARCHIVE_DAYS = 30      # 已处理 / 已忽略超过这么多天，移进 _归档/年-月/
ARCHIVE_DIR = "_归档"
HUB_DB = os.environ.get("WXINTAKE_HUB_DB") or os.path.join(HOME, ".agents", "hub", "index.db")
SKILL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

OPENSSL = "/usr/bin/openssl"
SECURITY = "/usr/bin/security"

LONG_POLL_SEC = 35
API_TIMEOUT_SEC = 15
CDN_TIMEOUT_SEC = 120
# 大文件（2026-12-20）：CDN 支持按段取。实测 1 条连接 0.4–0.5 MB/s、4 条 1.3、8 条 1.95；单条下几百 MB 会中途被断开。
INLINE_MAX = int(os.environ.get("WXINTAKE_INLINE_MAX", str(8 * 1024 * 1024)))   # 这么大以内当场下，更大的放后台
SEG = 4 * 1024 * 1024
CDN_WORKERS = 8
SEG_TIMEOUT_SEC = 30
DOWNLOAD_GIVE_UP_SEC = 24 * 3600                        # 一直连不上，多久后放弃
DISK_RESERVE = 5 * 1024 ** 3
BATCH_IDLE_SEC = int(os.environ.get("WXINTAKE_BATCH_IDLE", "600"))
RECEIPT_QUIET_SEC = float(os.environ.get("WXINTAKE_RECEIPT_QUIET", "4"))
STALE_TOKEN_ERRCODE = -14
SEEN_KEEP = 5000
WINDOW_SEC = int(os.environ.get("WXINTAKE_WINDOW_SEC", str(int(23.5 * 3600))))  # 留半小时余量
SEND_MIN_INTERVAL = 1.0
WAKE_MAX_CHARS = 2
REPLY_QUOTA = int(os.environ.get("WXINTAKE_REPLY_QUOTA", "10"))  # 每张回复凭证最多回几条（实测约 10，超了 ret=-2）
QUOTA_ERR = -2
# 断网时出件不判失败：留在出件箱隔一会儿再传（2026-12-21，断网 3 分钟就把 3 次机会用完）。间隔翻倍到 30 分钟，12 轮约 3 小时后才放弃
RETRY_FIRST_SEC, RETRY_MAX_SEC, RETRY_ROUNDS = 15, 1800, 12
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp"}
UPLOAD_IMAGE, UPLOAD_FILE = 1, 3

KNOWN_LOSSES = [
    "逐条转发的消息只记录到达收件箱的时间，原始发言人与原始发送时间不可得。",
    "批次标签是用户补充的来源说明，不是消息自带信息。",
    "合并转发的聊天记录不在 iLink 已知消息类型内，若收到会按不支持类型存档。",
]

ITEM_TEXT, ITEM_IMAGE, ITEM_VOICE, ITEM_FILE, ITEM_VIDEO = 1, 2, 3, 4, 5
KIND_NAME = {ITEM_TEXT: "text", ITEM_IMAGE: "image", ITEM_VOICE: "voice",
             ITEM_FILE: "file", ITEM_VIDEO: "video"}


# ---------------------------------------------------------------- 基础工具

def now() -> dt.datetime:
    return dt.datetime.now().astimezone()


def iso(t: dt.datetime | None = None) -> str:
    return (t or now()).isoformat(timespec="seconds")


def ensure_dir(path: str, mode: int = 0o700) -> None:
    os.makedirs(path, mode=mode, exist_ok=True)


def atomic_write(path: str, data: bytes, mode: int = 0o600) -> None:
    """写到同目录的隐藏 .part 再原子改名，读取方永远读不到半截文件。"""
    d, name = os.path.split(path)
    tmp = os.path.join(d, f".{name}.{os.getpid()}.part")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def atomic_json(path: str, obj) -> None:
    atomic_write(path, (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode())


def read_json(path: str, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


_log_lock = threading.Lock()


def log(level: str, msg: str) -> None:
    """只记元数据（类型、数量、序号、错误类别），不记消息内容和凭据。"""
    ensure_dir(STATE_DIR)
    line = f"{iso()} {level} {msg}\n"
    with _log_lock:
        try:
            if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > 5 * 1024 * 1024:
                os.replace(LOG_FILE, LOG_FILE + ".1")
            fd = os.open(LOG_FILE, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as f:
                f.write(line)
        except OSError:
            pass
    if sys.stderr.isatty() or os.environ.get("WXINTAKE_ECHO"):
        sys.stderr.write(line)


def notify(title: str, body: str) -> None:
    """Mac 通知（bot 失效时不能靠 bot 通知用户）。"""
    script = f'display notification {json.dumps(body)} with title {json.dumps(title)}'
    try:
        subprocess.run(["/usr/bin/osascript", "-e", script], timeout=10,
                       capture_output=True)
    except Exception:
        pass


def sanitize_name(s: str, limit: int = 40) -> str:
    s = re.sub(r'[\x00-\x1f/\\:*?"<>|]', " ", s)
    s = re.sub(r"\s+", " ", s).strip().strip(".")
    return s[:limit] or "未命名"


# ---------------------------------------------------------------- 钥匙串

def kc_set(account: str, token: str, service: str = KEYCHAIN_SERVICE) -> None:
    if not re.fullmatch(r"[A-Za-z0-9@:._\-=+/|]+", token or ""):
        raise RuntimeError("凭据含意外字符，拒绝写入钥匙串")
    if not re.fullmatch(r"[A-Za-z0-9@:._\-]+", account or ""):
        raise RuntimeError("bot id 含意外字符")
    # 经 stdin 交给 security -i，凭据不出现在进程参数里
    cmd = (f'add-generic-password -U -a "{account}" -s "{service}" '
           f'-l "WeChat Intake {service}" -w "{token}"\n')
    r = subprocess.run([SECURITY, "-i"], input=cmd, text=True, capture_output=True)
    if r.returncode != 0 or "error" in (r.stderr or "").lower():
        raise RuntimeError("写入钥匙串失败")


def kc_get(account: str, service: str = KEYCHAIN_SERVICE) -> str | None:
    r = subprocess.run([SECURITY, "find-generic-password", "-a", account,
                        "-s", service, "-w"], capture_output=True, text=True)
    if r.returncode != 0:
        return None
    return r.stdout.strip() or None


def kc_delete(account: str, service: str = KEYCHAIN_SERVICE) -> bool:
    r = subprocess.run([SECURITY, "delete-generic-password", "-a", account,
                        "-s", service], capture_output=True, text=True)
    return r.returncode == 0


# ---------------------------------------------------------------- HTTP

class HostRefused(Exception):
    pass


class NetDown(Exception):
    """网络不通或中途断开：过一会儿再试有用。"""


def is_net(e: Exception) -> bool:
    """网络问题（值得等一等再试），还是对方明确拒绝（再试没用）。"""
    if isinstance(e, urllib.error.HTTPError):
        return e.code >= 500
    return isinstance(e, (NetDown, urllib.error.URLError, ConnectionError, TimeoutError,
                          http.client.HTTPException))


def check_url(url: str) -> None:
    u = urllib.parse.urlparse(url)
    host = (u.hostname or "").lower()
    if u.scheme != "https" or not (host.endswith(ALLOWED_HOST_SUFFIX)
                                   or host == ALLOWED_HOST_SUFFIX[1:]):
        raise HostRefused(f"外连域名不在白名单：{u.scheme}://{host}")


def _common_headers() -> dict:
    return {"iLink-App-Id": ILINK_APP_ID, "iLink-App-ClientVersion": ILINK_CLIENT_VERSION}


def _auth_headers(token: str | None) -> dict:
    uin = base64.b64encode(str(random.getrandbits(32)).encode()).decode()
    h = {"Content-Type": "application/json", "AuthorizationType": "ilink_bot_token",
         "X-WECHAT-UIN": uin, **_common_headers()}
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


def base_info() -> dict:
    return {"channel_version": REF_PLUGIN_VERSION, "bot_agent": BOT_AGENT}


def http_request(method: str, url: str, *, body: bytes | None = None,
                 headers: dict | None = None, timeout: float = API_TIMEOUT_SEC) -> bytes:
    check_url(url)
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def api_post(base: str, endpoint: str, payload: dict, token: str | None,
             timeout: float = API_TIMEOUT_SEC) -> dict:
    url = base.rstrip("/") + "/" + endpoint
    raw = http_request("POST", url, body=json.dumps(payload).encode(),
                       headers=_auth_headers(token), timeout=timeout)
    return json.loads(raw.decode("utf-8"))


def api_get(base: str, endpoint: str, timeout: float = API_TIMEOUT_SEC) -> dict:
    url = base.rstrip("/") + "/" + endpoint
    raw = http_request("GET", url, headers=_common_headers(), timeout=timeout)
    return json.loads(raw.decode("utf-8"))


# ---------------------------------------------------------------- 状态

def load_state() -> dict:
    return read_json(STATE_FILE, {})


def save_state(st: dict) -> None:
    ensure_dir(STATE_DIR)
    atomic_json(STATE_FILE, st)


# ---------------------------------------------------------------- 登录

def make_qr_png(content: str, out: str) -> bool:
    try:
        r = subprocess.run(["/usr/bin/swift", os.path.join(SKILL_DIR, "bin", "qr.swift"),
                            content, out], capture_output=True, timeout=120)
        return r.returncode == 0 and os.path.exists(out)
    except Exception:
        return False


def _cleanup_qr() -> None:
    try:
        os.unlink(QR_PNG)
    except FileNotFoundError:
        pass


def cmd_login(args) -> int:
    ensure_dir(STATE_DIR)
    st = load_state()
    old_token = kc_get(st["bot_id"]) if st.get("bot_id") else None
    api = API_BASE_DEFAULT
    for _refresh in range(3):
        q = api_post(api, f"ilink/bot/get_bot_qrcode?bot_type={BOT_TYPE}",
                     {"local_token_list": [old_token] if old_token else []}, None)
        qrcode, qr_content = q.get("qrcode"), q.get("qrcode_img_content")
        if not qrcode or not qr_content:
            print("获取二维码失败。", flush=True)
            return 1
        if make_qr_png(qr_content, QR_PNG):
            subprocess.run(["/usr/bin/open", QR_PNG])
            print(f"QR_PNG={QR_PNG}", flush=True)
        print(f"QR_LINK={qr_content}", flush=True)
        print("请用手机微信主号扫码。", flush=True)
        poll_base, verify_code, deadline = api, None, time.time() + 300
        expired = False
        while time.time() < deadline:
            ep = f"ilink/bot/get_qrcode_status?qrcode={urllib.parse.quote(qrcode)}"
            if verify_code:
                ep += f"&verify_code={urllib.parse.quote(verify_code)}"
            try:
                s = api_get(poll_base, ep, timeout=LONG_POLL_SEC + 5)
            except (socket.timeout, TimeoutError, urllib.error.URLError):
                continue
            status = s.get("status")
            if status == "scaned":
                verify_code = None
                print("STATUS=scaned 已扫码，请在手机上确认。", flush=True)
            elif status == "need_verifycode":
                print(f"STATUS=need_verifycode 请把手机上显示的数字写入 {VERIFY_CODE_FILE}",
                      flush=True)
                try:
                    os.unlink(VERIFY_CODE_FILE)
                except FileNotFoundError:
                    pass
                t0 = time.time()
                while not os.path.exists(VERIFY_CODE_FILE) and time.time() - t0 < 300:
                    time.sleep(1)
                if not os.path.exists(VERIFY_CODE_FILE):
                    print("等待验证码超时。", flush=True)
                    return 1
                with open(VERIFY_CODE_FILE) as f:
                    verify_code = f.read().strip()
                os.unlink(VERIFY_CODE_FILE)
                continue
            elif status == "verify_code_blocked":
                print("STATUS=verify_code_blocked 多次输错，稍后重试。", flush=True)
                return 1
            elif status == "scaned_but_redirect":
                host = s.get("redirect_host")
                if host:
                    poll_base = f"https://{host}"
                    check_url(poll_base)
            elif status == "expired":
                print("STATUS=expired 二维码过期，刷新中。", flush=True)
                expired = True
                break
            elif status == "binded_redirect":
                print("STATUS=binded_redirect 该 bot 已绑定过本机，原凭据继续有效。", flush=True)
                _cleanup_qr()
                return 0
            elif status == "confirmed":
                bot_id, token = s.get("ilink_bot_id"), s.get("bot_token")
                if not bot_id or not token:
                    print("登录确认但缺少 bot id 或凭据。", flush=True)
                    return 1
                base = s.get("baseurl") or API_BASE_DEFAULT
                check_url(base)
                kc_set(bot_id, token)
                st.update({
                    "bot_id": bot_id,
                    "owner_user_id": s.get("ilink_user_id"),
                    "api_base": base,
                    "cdn_base": CDN_BASE_DEFAULT,
                    "get_updates_buf": "",
                    "login_state": "ok",
                    "logged_in_at": iso(),
                })
                save_state(st)
                _cleanup_qr()
                log("INFO", f"login confirmed bot_id={bot_id}")
                print("STATUS=confirmed 绑定成功，凭据已存入钥匙串。", flush=True)
                return 0
            time.sleep(1)
        if not expired:
            print("登录超时。", flush=True)
            return 1
    print("二维码多次过期，登录中止。", flush=True)
    return 1


# ---------------------------------------------------------------- 项目对应

class index_lock:
    """index.json 与 manifest 的跨进程写锁（守护进程、pull、done 共用）。"""

    def __enter__(self):
        ensure_dir(INBOX)
        self.f = open(INDEX_LOCK, "a+")
        fcntl.flock(self.f, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        fcntl.flock(self.f, fcntl.LOCK_UN)
        self.f.close()


_TAG_LINE = re.compile(r"微信标签\s*[:：]\s*(.+)")
_reg_cache: dict = {"at": 0.0, "rows": []}


def project_roots() -> list[str]:
    roots = set()
    try:
        for n in os.listdir(PROJECTS_ROOT):
            p = os.path.join(PROJECTS_ROOT, n)
            if os.path.isfile(os.path.join(p, "AGENTS.md")):
                roots.add(os.path.realpath(p))
    except FileNotFoundError:
        pass
    if os.path.exists(HUB_DB):  # 中台登记过的项目（只读）
        try:
            import sqlite3
            c = sqlite3.connect(f"file:{HUB_DB}?mode=ro", uri=True, timeout=2)
            for (r,) in c.execute("select root from projects"):
                if r and os.path.isfile(os.path.join(r, "AGENTS.md")):
                    roots.add(os.path.realpath(r))
            c.close()
        except Exception:  # noqa: BLE001
            pass
    return sorted(roots)


def tag_registry() -> list[tuple[str, str]]:
    """[(标签, 项目根)]，来自各项目 AGENTS.md 里的「微信标签：#xx #yy」一行。缓存 60 秒。"""
    if time.time() - _reg_cache["at"] < 60:
        return _reg_cache["rows"]
    rows = []
    for root in project_roots():
        try:
            with open(os.path.join(root, "AGENTS.md"), encoding="utf-8", errors="ignore") as f:
                head = f.read(20000)
        except OSError:
            continue
        for m in _TAG_LINE.finditer(head):
            for tag in re.findall(r"[#＃]([^\s#＃、,，;；]+)", m.group(1)):
                rows.append((tag, root))
    _reg_cache.update(at=time.time(), rows=rows)
    return rows


def match_project(label: str | None) -> dict:
    if not label:
        return {"match": "none"}
    word = label.split()[0].lstrip("#＃")
    reg = tag_registry()
    exact = sorted({r for t, r in reg if t == word})
    if len(exact) == 1:
        return {"match": "exact", "root": exact[0], "name": os.path.basename(exact[0])}
    if len(exact) > 1:
        return {"match": "ambiguous", "candidates": exact}
    fuzzy = sorted({r for t, r in reg if len(word) >= 2 and (t in word or word in t)})
    if len(fuzzy) == 1:
        return {"match": "fuzzy", "root": fuzzy[0], "name": os.path.basename(fuzzy[0])}
    if len(fuzzy) > 1:
        return {"match": "ambiguous", "candidates": fuzzy}
    return {"match": "none"}


# ---------------------------------------------------------------- 收件箱

def batch_index_path() -> str:
    return os.path.join(INBOX, "index.json")


class Inbox:
    """批次、manifest、索引的唯一写入方。"""

    def __init__(self, st: dict):
        self.st = st
        ensure_dir(INBOX)

    def _index(self) -> dict:
        return read_json(batch_index_path(), {"schema": "wechat-intake/index@1", "batches": []})

    def _index_upsert(self, man: dict) -> None:
        with index_lock():
            idx = self._index()
            old = next((b for b in idx["batches"] if b["dir"] == man["dir"]), {})
            rows = [b for b in idx["batches"] if b["dir"] != man["dir"]]
            row = {
                "batch_id": man["batch_id"], "dir": man["dir"], "label": man["label"],
                "project": (man.get("project") or {}).get("name"),
                "project_root": (man.get("project") or {}).get("root"),
                "status": man["status"], "opened_at": man["opened_at"],
                "sealed_at": man.get("sealed_at"),
                "item_count": count_items(man),
                "processed": old.get("processed", False),
                "processed_at": old.get("processed_at"),
            }
            for k in ("copied_to", "copied_at", "ignored", "ignored_at", "archived"):
                if k in old:
                    row[k] = old[k]
            rows.append(row)
            rows.sort(key=lambda b: b["opened_at"])
            idx["batches"] = rows
            idx["updated_at"] = iso()
            atomic_json(batch_index_path(), idx)

    def man_path(self, d: str) -> str:
        return os.path.join(INBOX, d, "manifest.json")

    def load_man(self, d: str) -> dict | None:
        return read_json(self.man_path(d), None)

    def save_man(self, man: dict) -> None:
        atomic_json(self.man_path(man["dir"]), man)
        self._index_upsert(man)

    def _next_batch_id(self, t: dt.datetime) -> str:
        day = t.strftime("%m%d")
        ctr = self.st.setdefault("batch_counter", {})
        n = ctr.get(day, 0) + 1
        self.st["batch_counter"] = {day: n}
        return f"{day}-{n:02d}"

    def open_batch(self, label: str | None, label_raw: str | None) -> dict:
        t = now()
        name = f"{t:%Y-%m-%d_%H%M}_{sanitize_name(label)}" if label else f"{t:%Y-%m-%d}_未归类"
        d, k = name, 2
        if label:
            while os.path.exists(os.path.join(INBOX, d)):
                d = f"{name}_{k}"
                k += 1
        else:
            # 当天的未归类批次续用；但已被分拣过（忽略 / 归入 / 处理）的不再往里塞，另开一个
            rows = {r["dir"]: r for r in self._index()["batches"]}
            while True:
                r = rows.get(d) or {}
                m = self.load_man(d)
                touched = r.get("ignored") or r.get("processed") or r.get("project_root") \
                    or (m and (m.get("project") or {}).get("match") == "manual")
                if not (m and touched):
                    break
                d = f"{name}_{k}"
                k += 1
            existing = self.load_man(d)
            if existing:  # 当天的未归类批次续用
                existing["status"] = "open"
                existing.pop("sealed_at", None)
                existing.pop("sealed_reason", None)
                self.save_man(existing)
                return existing
        ensure_dir(os.path.join(INBOX, d, "raw"))
        man = {
            "schema": "wechat-intake/manifest@1",
            "batch_id": self._next_batch_id(t),
            "label": label, "label_raw": label_raw,
            "dir": d, "status": "open",
            "opened_at": iso(t),
            "known_losses": KNOWN_LOSSES,
            "project": match_project(label) if label else {"match": "none"},
            "items": [],
        }
        self.save_man(man)
        log("INFO", f"batch opened {man['batch_id']} labeled={bool(label)}")
        return man

    def seal(self, d: str, reason: str) -> dict | None:
        man = self.load_man(d)
        if not man or man["status"] == "sealed":
            return man
        man["status"] = "sealed"
        man["sealed_at"] = iso()
        man["sealed_reason"] = reason
        self.save_man(man)
        log("INFO", f"batch sealed {man['batch_id']} reason={reason}")
        return man

    def current(self) -> dict | None:
        cur = self.st.get("current_batch")
        return self.load_man(cur["dir"]) if cur else None

    def expire_if_idle(self) -> dict | None:
        cur = self.st.get("current_batch")
        if not cur:
            return None
        idle = time.time() - cur["last_at"] > BATCH_IDLE_SEC
        new_day = cur.get("label") is None and cur.get("day") != f"{now():%Y-%m-%d}"
        if idle or new_day:
            man = self.seal(cur["dir"], "idle" if idle else "day_rollover")
            self.st["current_batch"] = None
            return man
        return None

    def target_for_content(self) -> dict:
        self.expire_if_idle()
        cur = self.st.get("current_batch")
        if cur:
            cur["last_at"] = time.time()
            return self.load_man(cur["dir"])
        man = self.open_batch(None, None)
        self.st["current_batch"] = {"dir": man["dir"], "label": None,
                                    "last_at": time.time(), "day": f"{now():%Y-%m-%d}"}
        return man

    def start_labeled(self, label: str, label_raw: str) -> tuple[dict | None, dict]:
        prev = None
        cur = self.st.get("current_batch")
        if cur:
            prev = self.seal(cur["dir"], "new_label")
        man = self.open_batch(label, label_raw)
        self.st["current_batch"] = {"dir": man["dir"], "label": label, "last_at": time.time()}
        return prev, man

    def end_current(self) -> dict | None:
        cur = self.st.get("current_batch")
        if not cur:
            return None
        man = self.seal(cur["dir"], "end_cmd")
        self.st["current_batch"] = None
        return man


def project_note(pj: dict) -> str:
    m = pj.get("match")
    if m in ("exact", "fuzzy"):
        return f"→ 项目：{pj['name']}"
    if m == "ambiguous":
        return "→ 项目：标签对应多个项目，整理时再定"
    return "→ 项目：未匹配（项目 AGENTS.md 里登记「微信标签：#xx」后可自动对应）"


def count_items(man: dict) -> int:
    """有效条目数：不含标签行与重复条目。"""
    return len([i for i in man["items"]
                if i["kind"] != "label" and i.get("status") != "duplicate"])


def human(n: int | float) -> str:
    for u, k in (("GB", 1 << 30), ("MB", 1 << 20)):
        if n >= k:
            return f"{n / k:.1f}{u}"
    return f"{max(1, round((n or 0) / 1024))}KB"


def unique_name(d: str, name: str) -> str:
    base, ext = os.path.splitext(name)
    cand, k = name, 2
    while os.path.exists(os.path.join(d, cand)):
        cand = f"{base} ({k}){ext}"
        k += 1
    return cand


def image_ext(head: bytes) -> str:
    if head.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if head.startswith(b"\x89PNG"):
        return ".png"
    if head.startswith(b"GIF8"):
        return ".gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp"
    if head[4:12] in (b"ftypheic", b"ftypheix", b"ftypmif1"):
        return ".heic"
    return ".bin"


# ---------------------------------------------------------------- 媒体

def parse_aes_key(item: dict, kind: str) -> bytes | None:
    if kind == "image":
        hx = (item.get("image_item") or {}).get("aeskey")
        if hx and re.fullmatch(r"[0-9a-fA-F]{32}", hx):
            return bytes.fromhex(hx)
    sub = item.get(f"{kind}_item") or {}
    b64 = (sub.get("media") or {}).get("aes_key")
    if not b64:
        return None
    raw = base64.b64decode(b64)
    if len(raw) == 16:
        return raw
    if len(raw) == 32 and re.fullmatch(rb"[0-9a-fA-F]{32}", raw):
        return bytes.fromhex(raw.decode())
    raise ValueError(f"aes_key 长度异常：{len(raw)}")


def media_url(media: dict, cdn_base: str) -> str:
    if media.get("full_url"):
        return media["full_url"]
    q = media.get("encrypt_query_param")
    if not q:
        raise ValueError("缺少下载参数")
    return f"{cdn_base.rstrip('/')}/download?encrypted_query_param={urllib.parse.quote(q, safe='')}"


def raw_item(raw: dict, idx: int) -> dict:
    """清单里第 idx 条对应原始消息的哪一条：开头是光秃秃的标签行时，它不占序号（见 handle）。"""
    items = raw.get("item_list") or []
    head = ((items[0].get("text_item") or {}).get("text") or "").strip() if items and items[0].get("type") == ITEM_TEXT else ""
    if is_tag(head) and not head.partition("\n")[2].strip():
        idx += 1
    return items[idx]


class TooBig(Exception):
    """超过当场下载的大小，要放后台。"""


class Expired(Exception):
    """CDN 明确说没有（链接过期、已删）：重试没用。"""


class NoResume(Expired):
    """服务端不给按段取，大文件没法这样下。"""


def open_range(url: str, start: int, end: int):
    """取 [start, end]。返回 (字节迭代器, 总长)；服务端不支持按段取时 start 必须是 0，给整份。"""
    check_url(url)
    req = urllib.request.Request(url, headers={"Range": f"bytes={start}-{end}"})
    try:
        resp = urllib.request.urlopen(req, timeout=SEG_TIMEOUT_SEC)
    except urllib.error.HTTPError as e:
        if e.code in (400, 401, 403, 404, 410):
            raise Expired(f"HTTP {e.code}") from None
        raise
    m = re.match(r"bytes (\d+)-\d+/(\d+)", resp.headers.get("Content-Range") or "")
    if resp.status == 206 and m and int(m.group(1)) == start:
        total = int(m.group(2))
    elif resp.status == 200 and start == 0:
        total = int(resp.headers.get("Content-Length") or 0)
    else:
        resp.close()
        raise NoResume("服务端不支持分段下载") if resp.status == 200 else OSError("服务端给的不是要的那一段")

    def it():
        with resp:
            while True:
                b = resp.read(65536)
                if not b:
                    return
                yield b
    return it(), total


def fetch_bytes(url: str) -> bytes:
    """当场下完（INLINE_MAX 以内）；断了从断的地方接着。更大的抛 TooBig。单独成函数，便于测试替换。"""
    buf, total, last = bytearray(), None, None
    for attempt in range(5):
        try:
            it, total = open_range(url, len(buf), max(len(buf), INLINE_MAX - 1))
            if total > INLINE_MAX:
                raise TooBig(total)
            for b in it:
                buf += b
            if len(buf) == total or not total:
                return bytes(buf)
            last = OSError("没收全")
        except (HostRefused, TooBig):
            raise
        except Expired as e:
            raise RuntimeError(f"CDN 下载失败：{e}") from None
        except Exception as e:  # noqa: BLE001
            last = e
        time.sleep(min(8, 2 * (attempt + 1)))
    raise RuntimeError(f"CDN 下载失败：{type(last).__name__}")


class Download:
    """把一个大文件的密文下到 d/cipher：分段、几条连接同时下，每段下完记进 d/got.json；断线、重启后只补缺的段。"""

    def __init__(self, url: str, d: str, stop: threading.Event):
        self.url, self.d, self.stop = url, d, stop
        self.path, self.book = os.path.join(d, "cipher"), os.path.join(d, "got.json")
        b = read_json(self.book, {})
        self.total = b.get("total") or 0
        self.done = set(b.get("done") or []) if os.path.exists(self.path) else set()
        self.lock, self.live, self.err = threading.Lock(), {}, None      # live：正在下的段 → 已收字节
        self.last_ok = time.time()

    def n(self) -> int:
        return -(-self.total // SEG)

    def seg_len(self, i: int) -> int:
        return min(SEG, self.total - i * SEG)

    def got(self) -> int:
        with self.lock:
            return sum(self.seg_len(i) for i in self.done) + sum(self.live.values())

    def _probe(self) -> None:
        wait = 1
        while not self.total:
            try:
                it, self.total = open_range(self.url, 0, 15)
                it.close()
                self.last_ok = time.time()
                if not self.total:
                    raise Expired("不知道文件多大")
            except (Expired, HostRefused):
                raise
            except Exception as e:  # noqa: BLE001
                self._tired(e)
                if self.stop.wait(wait):
                    raise InterruptedError from None
                wait = min(60, wait * 2)

    def _tired(self, e: Exception) -> None:
        if time.time() - self.last_ok > DOWNLOAD_GIVE_UP_SEC:
            raise RuntimeError(f"一天都没连上（{type(e).__name__}）") from None

    def _seg(self, fd: int, i: int) -> None:
        pos, end = i * SEG, i * SEG + self.seg_len(i)
        it, total = open_range(self.url, pos, end - 1)
        if total != self.total:
            raise Expired("文件大小变了")
        for b in it:
            if self.stop.is_set():
                raise InterruptedError
            b = b[:end - pos]
            os.pwrite(fd, b, pos)
            pos += len(b)
            with self.lock:
                self.live[i] = pos - i * SEG
            if pos >= end:
                break
        if pos != end:
            raise OSError("没收全")

    def _worker(self, fd: int, todo: collections.deque) -> None:
        wait = 1
        while not self.stop.is_set() and not self.err:
            try:
                i = todo.popleft()
            except IndexError:
                return
            try:
                self._seg(fd, i)
                with self.lock:
                    self.live.pop(i, None)
                    self.done.add(i)
                    self.last_ok, wait = time.time(), 1
                    atomic_json(self.book, {"total": self.total, "done": sorted(self.done)})
            except InterruptedError:
                return
            except Exception as e:  # noqa: BLE001
                with self.lock:
                    self.live.pop(i, None)
                todo.appendleft(i)
                try:
                    if isinstance(e, (Expired, HostRefused)):
                        raise
                    self._tired(e)
                except Exception as fatal:  # noqa: BLE001
                    self.err = fatal
                    return
                if self.stop.wait(wait):
                    return
                wait = min(60, wait * 2)

    def run(self) -> str:
        """下完返回密文路径；停机抛 InterruptedError；没救了抛原因。"""
        ensure_dir(self.d)
        self._probe()
        free = shutil.disk_usage(self.d).free
        left = self.total - sum(self.seg_len(i) for i in self.done)
        if free < left + self.total + DISK_RESERVE:                  # 密文和解开的各要一份
            raise RuntimeError(f"Mac 硬盘不够（还剩 {human(free)}，要 {human(left + self.total)}，另外留 {human(DISK_RESERVE)}）")
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            while len(self.done) < self.n():
                todo = collections.deque(i for i in range(self.n()) if i not in self.done)
                ts = [threading.Thread(target=self._worker, args=(fd, todo), daemon=True)
                      for _ in range(min(CDN_WORKERS, len(todo)))]
                [t.start() for t in ts]
                [t.join() for t in ts]
                if self.stop.is_set():
                    raise InterruptedError
                if self.err:
                    raise self.err
        finally:
            os.close(fd)
        return self.path


def decrypt_to(cipher: bytes | str, key: bytes, out_path: str) -> None:
    """cipher：密文本身，或密文文件的路径（大文件；解完不删它）。"""
    d = os.path.dirname(out_path)
    mine = not isinstance(cipher, str)
    tmp_in = os.path.join(d, f".dl.{os.getpid()}.enc.part") if mine else cipher
    tmp_out = os.path.join(d, f".{os.path.basename(out_path)}.{os.getpid()}.part")
    if mine:
        with open(tmp_in, "wb") as f:
            f.write(cipher)
    try:
        r = subprocess.run([OPENSSL, "enc", "-d", "-aes-128-ecb", "-K", key.hex(),
                            "-in", tmp_in, "-out", tmp_out], capture_output=True)
        if r.returncode != 0:
            raise RuntimeError("AES 解密失败")
        os.chmod(tmp_out, 0o600)
        os.replace(tmp_out, out_path)
    finally:
        for p in ((tmp_in, tmp_out) if mine else (tmp_out,)):
            try:
                os.unlink(p)
            except FileNotFoundError:
                pass


def _digest(path: str, algo: str) -> str:
    h = hashlib.new(algo)
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------- 台账

def ledger_append(entry: dict) -> None:
    """出入都记一行：时间、方向、批次或发送单、文件、哈希、项目、来源。只追加。"""
    ensure_dir(INBOX)
    entry = {"at": iso(), **entry}
    line = json.dumps(entry, ensure_ascii=False) + "\n"
    with _log_lock:
        fd = os.open(LEDGER_FILE, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            f.write(line)


# ---------------------------------------------------------------- 出件：上传

def encrypt_file(src: str, key: bytes, out: str) -> None:
    r = subprocess.run([OPENSSL, "enc", "-aes-128-ecb", "-K", key.hex(), "-in", src,
                        "-out", out], capture_output=True)
    if r.returncode != 0:
        raise RuntimeError("AES 加密失败")


def upload_media(api: str, token: str, cdn_base: str, to_user: str, path: str,
                 media_type: int, workdir: str) -> dict:
    """加密 → getuploadurl → CDN 上传，返回发消息所需的引用。"""
    rawsize = os.path.getsize(path)
    rawmd5 = _digest(path, "md5")
    key = os.urandom(16)
    filekey = os.urandom(16).hex()
    enc_path = os.path.join(workdir, f".up.{filekey}.enc")
    encrypt_file(path, key, enc_path)
    try:
        filesize = os.path.getsize(enc_path)
        resp = api_post(api, "ilink/bot/getuploadurl", {
            "filekey": filekey, "media_type": media_type, "to_user_id": to_user,
            "rawsize": rawsize, "rawfilemd5": rawmd5, "filesize": filesize,
            "no_need_thumb": True, "aeskey": key.hex(), "base_info": base_info()}, token)
        url = (resp.get("upload_full_url") or "").strip()
        if not url:
            up = resp.get("upload_param")
            if not up:
                raise RuntimeError(f"getuploadurl 未返回上传地址 ret={resp.get('ret')} "
                                   f"errmsg={resp.get('errmsg')}")
            url = (f"{cdn_base.rstrip('/')}/upload?encrypted_query_param="
                   f"{urllib.parse.quote(up, safe='')}&filekey={urllib.parse.quote(filekey)}")
        check_url(url)
        with open(enc_path, "rb") as f:
            body = f.read()
        last: Exception | None = None
        for attempt in range(3):
            try:
                req = urllib.request.Request(url, data=body, method="POST",
                                             headers={"Content-Type": "application/octet-stream"})
                with urllib.request.urlopen(req, timeout=300) as r:
                    dp = r.headers.get("x-encrypted-param")
                if not dp:
                    raise RuntimeError("CDN 响应缺少 x-encrypted-param")
                return {"encrypt_query_param": dp, "aes_key_hex": key.hex(),
                        "rawsize": rawsize, "filesize": filesize, "md5": rawmd5}
            except urllib.error.HTTPError as e:
                if 400 <= e.code < 500:
                    raise RuntimeError(f"CDN 拒绝上传 {e.code}: "
                                       f"{e.headers.get('x-error-message', '')}") from e
                last = e
            except Exception as e:  # noqa: BLE001
                last = e
            time.sleep(2 * (attempt + 1))
        raise (NetDown if is_net(last) else RuntimeError)(f"CDN 上传失败：{type(last).__name__}: {last}")
    finally:
        try:
            os.unlink(enc_path)
        except FileNotFoundError:
            pass


def media_item_for(path: str, up: dict, name: str) -> dict:
    media = {"encrypt_query_param": up["encrypt_query_param"],
             # 官方插件的写法：base64(hex 字符串)
             "aes_key": base64.b64encode(up["aes_key_hex"].encode()).decode(),
             "encrypt_type": 1}
    if os.path.splitext(name)[1].lower() in IMAGE_EXTS:
        return {"type": ITEM_IMAGE, "image_item": {"media": media, "mid_size": up["filesize"]}}
    return {"type": ITEM_FILE, "file_item": {"media": media, "file_name": name,
                                             "len": str(up["rawsize"])}}


# ---------------------------------------------------------------- 出件：发送单

BIG_JOB = 10 * 1024 * 1024


def job_bytes(jdir: str) -> int:
    j = read_json(os.path.join(jdir, "job.json"), None) or {}
    return sum(f.get("size", 0) for f in j.get("files", []))


def retry_waiting(jdir: str, ctx_at: float = 0) -> bool:
    """这张发送单因为断网在等下一次重试吗？用户刚开口过（新凭证）就不等了，马上试。"""
    r = (read_json(os.path.join(jdir, "job.json"), None) or {}).get("retry") or {}
    return time.time() < r.get("next", 0) and ctx_at <= r.get("at", 0)


def outbox_retrying() -> int:
    try:
        return len([n for n in os.listdir(OUTBOX_DIR) if not n.startswith(".")
                    and (read_json(os.path.join(OUTBOX_DIR, n, "job.json"), None) or {}).get("retry")])
    except FileNotFoundError:
        return 0


def outbox_count() -> int:
    try:
        return len([n for n in os.listdir(OUTBOX_DIR) if not n.startswith(".")])
    except FileNotFoundError:
        return 0


def cmd_send(args) -> int:
    """agent 调用的入口：把文件快照进出件箱。不读凭据、不联网。"""
    import argparse
    ap = argparse.ArgumentParser(prog="wxintake.py send")
    ap.add_argument("files", nargs="*")
    ap.add_argument("--note", default="", help="附言，如：立面方案第三版")
    ap.add_argument("--project", default="", help="项目名")
    ap.add_argument("--agent", default="", help="来源 agent，如 Claude Code / Codex / agy")
    ap.add_argument("--text", default="", help="只发一段文字（可与文件同发）")
    a = ap.parse_args(args)
    if not a.files and not a.text:
        print("没有要发送的文件或文字。", file=sys.stderr)
        return 2
    paths = []
    for f in a.files:
        p = os.path.abspath(os.path.expanduser(f))
        if not os.path.isfile(p):
            print(f"文件不存在：{p}", file=sys.stderr)
            return 2
        paths.append(p)
    ensure_dir(OUTBOX_DIR)
    job_id = f"{now():%Y%m%d-%H%M%S}-{os.urandom(3).hex()}"
    tmp = os.path.join(OUTBOX_DIR, f".{job_id}.part")
    os.makedirs(os.path.join(tmp, "files"), mode=0o700)
    files = []
    for p in paths:
        name = os.path.basename(p)
        dst = unique_name(os.path.join(tmp, "files"), name)
        subprocess.run(["/bin/cp", "-p", p, os.path.join(tmp, "files", dst)], check=True)
        files.append({"name": name, "stored": dst, "source_path": p,
                      "size": os.path.getsize(p), "sha256": _digest(p, "sha256")})
    job = {"schema": "wechat-intake/outjob@1", "id": job_id, "created_at": iso(),
           "agent": a.agent, "project": a.project, "note": a.note, "text": a.text,
           "files": files}
    atomic_json(os.path.join(tmp, "job.json"), job)
    os.replace(tmp, os.path.join(OUTBOX_DIR, job_id))
    st = load_state()
    window = ""
    last = st.get("ctx_at")
    if not last or time.time() - last > WINDOW_SEC:
        window = ("\n窗口过期：请告诉用户「去 AI传送门随便发个字」，"
                  "用户一开口，排队的文件自动补发。")
    print(f"已投入出件箱 {job_id}：{len(files)} 个文件{window}")
    return 0


def set_clipboard(text: str) -> bool:
    env = dict(os.environ, LANG="en_US.UTF-8", LC_ALL="en_US.UTF-8")
    return subprocess.run(["/usr/bin/pbcopy"], input=text.encode("utf-8"), env=env).returncode == 0


# ---------------------------------------------------------------- 守护进程

def is_tag(text: str) -> bool:
    return text[:1] in ("#", "＃")


# 用户随手回一句只为续窗口（2026-12-14 用户定：收到 / ok / 👌 / 任意表情都算）：整条只由这些词、表情、标点组成才算，
# 夹着别的内容（「收到，层高改 3.6」）照常入库
WAKE_WORDS = re.compile(
    r"(?:收到|好的|好滴|好嘞|好|ok(?:ay)?|okk+|嗯|恩|哦|噢|喔|行|可以|没问题|知道|了解|明白|在吗|在不在|在|你好|您好|hi|hello|"
    r"哈|嘿|谢谢|多谢|感谢|辛苦|续一下|续上|续期|续窗口|续|啊|呀|吧|了|啦|哒|的|呢)+")
WX_EMOJI = re.compile(r"\[[^\[\]\s\d]{1,6}\]|/:[^\s\u4e00-\u9fff]{1,8}")     # 微信自带表情的文字形式：[强]、[OK]、/:strong


def is_wake(text: str) -> bool:
    t = text.strip()
    if not t or is_tag(t):
        return False
    if len(t) <= WAKE_MAX_CHARS:
        return True
    t = unicodedata.normalize("NFKC", WX_EMOJI.sub("", t)).lower()
    # 去掉表情（含肤色、连接符、系统字库还不认识的新表情）、标点、空白，只剩字母、汉字、数字
    t = "".join(c for c in t if unicodedata.category(c)[0] in "LN")
    return not t or bool(WAKE_WORDS.fullmatch(t))


class Daemon:
    def __init__(self):
        self.lock = threading.RLock()
        self.st = load_state()
        if not self.st.get("bot_id"):
            raise SystemExit("尚未绑定，请先运行 login。")
        self.inbox = Inbox(self.st)
        self.token: str | None = None
        self.ctx_token: str | None = None
        self.pending: dict | None = None  # 待发回执的累计
        self.last_inbound = 0.0
        self.stop = threading.Event()
        self.alerted: set[str] = set()
        self.seen = list(self.st.get("seen_ids", []))
        self.seen_set = set(self.seen)
        self.send_lock = threading.Lock()
        self.last_send_t = 0.0
        self.started_at = iso()
        self.quota_noticed = False
        self.dl: Download | None = None        # 正在下的大文件
        self.dl_wake = threading.Event()
        self._load_ctx()

    # -- 回复凭证（24 小时窗口），存钥匙串，重启后仍可在窗口内出件
    def _load_ctx(self) -> None:
        v = kc_get(self.st["bot_id"], KEYCHAIN_CTX_SERVICE)
        if v and "|" in v:
            t, _, tok = v.partition("|")
            try:
                self.ctx_token, self.st["ctx_at"] = tok, float(t)
            except ValueError:
                pass

    def _save_ctx(self, tok: str) -> None:
        if tok == self.ctx_token and time.time() - self.st.get("ctx_at", 0) < 60:
            return
        if tok != self.ctx_token:
            self.st["ctx_used"] = 0          # 新凭证，配额重置
            self.quota_noticed = False
        self.ctx_token = tok
        self.st["ctx_at"] = time.time()
        try:
            kc_set(self.st["bot_id"], f"{self.st['ctx_at']:.0f}|{tok}", KEYCHAIN_CTX_SERVICE)
        except Exception as e:  # noqa: BLE001
            log("WARN", f"context token not persisted ({type(e).__name__}); kept in memory")

    def window_open(self) -> bool:
        return bool(self.ctx_token) and time.time() - self.st.get("ctx_at", 0) < WINDOW_SEC

    def quota_left(self) -> int:
        return REPLY_QUOTA - int(self.st.get("ctx_used", 0))

    def can_ship(self) -> bool:
        """出件箱能不能发：窗口开着，且留 1 条配额给"还有没发完"的提示。"""
        return self.window_open() and self.quota_left() > 1

    # -- 状态持久化
    def persist(self) -> None:
        with self.lock:
            self.seen = self.seen[-SEEN_KEEP:]
            self.st["seen_ids"] = self.seen
            save_state(self.st)
            self.write_status()

    def write_status(self) -> None:
        """公开状态（中台读）：不含任何凭据、消息内容。"""
        st = self.st
        ca = st.get("ctx_at") if self.ctx_token else None
        cur = st.get("current_batch") or {}
        try:
            atomic_json(STATUS_FILE, {
                "schema": "wechat-intake/status@1", "name": "AI传送门", "version": VERSION,
                "pid": os.getpid(), "updated_at": iso(), "started_at": self.started_at,
                "login_state": st.get("login_state"), "credential_state": st.get("credential_state"),
                "last_poll_ok_at": st.get("last_poll_ok_at"),
                "last_poll_error_at": st.get("last_poll_error_at"),
                "last_inbound_at": st.get("last_inbound_at"),
                "last_outbound_at": st.get("last_outbound_at"),
                "window_open": bool(ca and time.time() - ca < WINDOW_SEC),
                "window_until": iso(dt.datetime.fromtimestamp(ca + WINDOW_SEC).astimezone())
                if ca else None,
                "outbox_pending": outbox_count(),
                "outbox_retrying": outbox_retrying(),      # 其中因为断网在等重试的
                "downloads": self.download_status(),
                "reply_quota_left": self.quota_left() if self.ctx_token else 0,
                "current_batch": {"dir": cur.get("dir"), "label": cur.get("label")} if cur else None,
                "inbox": INBOX, "skill_dir": SKILL_DIR, "ledger": LEDGER_FILE,
                "cli": [sys.executable, os.path.abspath(__file__)],   # 中台调 assign / skip 用
                # 给中台等调用方：怎么投发送单（不接触凭据）
                "send_cmd": [sys.executable, os.path.abspath(__file__), "send"],
            })
        except OSError:
            pass

    def mark(self, key: str, value) -> None:
        with self.lock:
            self.st[key] = value
            self.persist()

    def alert_once(self, key: str, title: str, body: str) -> None:
        if key not in self.alerted:
            self.alerted.add(key)
            notify(title, body)

    # -- 凭据
    def load_token(self) -> str | None:
        tok = kc_get(self.st["bot_id"])
        if not tok:
            self.mark("credential_state", "unavailable")
            self.alert_once("kc", "微信收件箱", "取不到钥匙串凭据（钥匙串锁定或已删除），收件暂停。")
            log("WARN", "keychain token unavailable")
            return None
        if self.st.get("credential_state") != "ok":
            self.mark("credential_state", "ok")
        self.alerted.discard("kc")
        return tok

    # -- 发送
    def send_item(self, item: dict) -> tuple[bool, str]:
        """串行、限频地发一条（item_list 恒为一项，与官方插件一致）。"""
        to = self.st.get("owner_user_id")
        if not (to and self.token):
            return False, "未登录或缺少用户"
        with self.send_lock:
            gap = SEND_MIN_INTERVAL - (time.time() - self.last_send_t)
            if gap > 0:
                time.sleep(gap)
            cid = f"wechat-intake:{int(time.time() * 1000)}-{random.getrandbits(32):08x}"
            payload = {"msg": {"from_user_id": "", "to_user_id": to, "client_id": cid,
                               "message_type": 2, "message_state": 2,
                               "item_list": [item], "context_token": self.ctx_token},
                       "base_info": base_info()}
            if self.quota_left() <= 0:
                return False, "quota"
            try:
                r = api_post(self.st["api_base"], "ilink/bot/sendmessage", payload, self.token)
                err = r.get("ret") or r.get("errcode")
                ok, why = (not err), (f"ret={err} {r.get('errmsg') or ''}".strip() if err else "")
                if ok:
                    self.st["ctx_used"] = int(self.st.get("ctx_used", 0)) + 1
                elif err == QUOTA_ERR:          # 配额用完（或凭证失效）：等用户下次开口
                    self.st["ctx_used"] = REPLY_QUOTA
                    why = "quota"
            except Exception as e:  # noqa: BLE001
                # 读超时可能已经送到了，不算「没发出去」，免得重发刷屏
                ok, why = False, "net" if is_net(e) and not isinstance(e, TimeoutError) else type(e).__name__
            finally:
                self.last_send_t = time.time()
        if not ok:
            log("ERROR", f"sendmessage failed {why}")
        return ok, why

    def send_text(self, text: str) -> bool:
        ok, _ = self.send_item({"type": ITEM_TEXT, "text_item": {"text": text}})
        self.mark("last_receipt_ok" if ok else "last_receipt_error", iso())
        return ok

    # -- 出件箱：串行处理 agent 投来的发送单
    def outbox_loop(self, lane: str = "small") -> None:
        """两条通道：small 处理总量 ≤ 10MB 的发送单，big 处理大件；大文件慢慢传时不挡小件。
        真正发消息仍经 send_lock 串行、限频。"""
        ensure_dir(OUTBOX_DIR)
        held_notice = False
        while not self.stop.wait(2):
            try:
                jobs = [n for n in os.listdir(OUTBOX_DIR) if not n.startswith(".")]
            except FileNotFoundError:
                continue
            jobs = sorted(n for n in jobs
                          if (job_bytes(os.path.join(OUTBOX_DIR, n)) > BIG_JOB) == (lane == "big"))
            if not jobs:
                held_notice = False
                continue
            if not self.can_ship():
                if not held_notice:
                    log("INFO", f"outbox[{lane}] holding {len(jobs)} job(s): window closed")
                    held_notice = True
                continue
            held_notice = False
            for j in jobs:
                if self.stop.is_set() or not self.can_ship():
                    break
                if retry_waiting(os.path.join(OUTBOX_DIR, j), self.st.get("ctx_at", 0)):
                    continue
                self.process_job(os.path.join(OUTBOX_DIR, j))
            if jobs and self.window_open() and self.quota_left() == 1 and not self.quota_noticed:
                self.quota_noticed = True
                n = outbox_count()
                if n:
                    self.send_item({"type": ITEM_TEXT, "text_item": {"text":
                        f"还有 {n} 件没发完（微信限制每次最多回 {REPLY_QUOTA} 条），回个字继续"}})

    def process_job(self, jdir: str) -> None:
        """按进度发：说明行、文字、每个文件各占 1 条配额；进度写回 job.json，中断或配额用完后从断点继续。"""
        jpath = os.path.join(jdir, "job.json")
        job = read_json(jpath, None)
        if not job:
            return
        prog = job.setdefault("progress", {"text": False, "head": False, "files": {}, "tries": {}})
        save = lambda: atomic_json(jpath, job)  # noqa: E731
        api = self.st.get("api_base", API_BASE_DEFAULT)
        cdn = self.st.get("cdn_base", CDN_BASE_DEFAULT)
        src = " · ".join(x for x in (job.get("agent"), job.get("project")) if x)
        names = "、".join(f["name"] for f in job["files"])
        head = "📎 " + (job.get("note") or names or "消息")
        if src:
            head += f"\n来自 {src}"
        if job["files"] and job.get("note"):
            head += f"\n{names}"

        def ship(item) -> bool | None:
            """True 发出；None 配额用完（留在出件箱）；False 真失败；断网抛 NetDown。"""
            if not self.can_ship():
                return None
            ok, why = self.send_item(item)
            if ok:
                return True
            if why == "net":
                raise NetDown("发消息时网络断了")
            return None if why == "quota" else False

        def later(why: str) -> bool:
            """断网：记下什么时候再试，发送单留在出件箱。试满轮数返回 False。"""
            n = (job.get("retry") or {}).get("n", 0) + 1
            if n >= RETRY_ROUNDS:
                return False
            t = time.time()
            job["retry"] = {"n": n, "at": t, "next": t + min(RETRY_MAX_SEC, RETRY_FIRST_SEC * 2 ** (n - 1)),
                            "error": why[:200]}
            save()
            log("WARN", f"outbox job {job['id']} network down, retry {n}")
            self.write_status()
            return True

        steps = []
        if job.get("text"):
            steps.append(("text", {"type": ITEM_TEXT, "text_item": {"text": job["text"]}}))
        if job["files"] or not job.get("text"):
            steps.append(("head", {"type": ITEM_TEXT, "text_item": {"text": head}}))
        for key, item in steps:
            if prog[key]:
                continue
            try:
                r = ship(item)
            except NetDown as e:
                if later(str(e)):
                    return
                r = False
            if r is None:
                save()
                return
            prog[key] = True  # 文字被拒也不重发，免得刷屏
            if not r:
                prog.setdefault("errors", {})[key] = "没发出去"
            job.pop("retry", None)
            save()
        for f in job["files"]:
            st = prog["files"].get(f["stored"])
            if st in ("sent", "failed"):
                continue
            if not self.can_ship():
                save()
                return
            path = os.path.join(jdir, "files", f["stored"])
            err = ""
            try:
                is_img = os.path.splitext(f["name"])[1].lower() in IMAGE_EXTS
                up = upload_media(api, self.token, cdn, self.st["owner_user_id"], path,
                                  UPLOAD_IMAGE if is_img else UPLOAD_FILE, jdir)
                r = ship(media_item_for(path, up, f["name"]))
                if r is None:
                    save()
                    return
                if r:
                    prog["files"][f["stored"]] = "sent"
                    job.pop("retry", None)
                else:
                    err = "发送被拒"
            except Exception as e:  # noqa: BLE001
                err = f"{type(e).__name__}: {e}"[:200]
                if is_net(e):
                    if later(err):
                        return
                    err, prog["tries"][f["stored"]] = "网络一直不通，没传上去", 3
            if err:
                n = prog["tries"][f["stored"]] = prog["tries"].get(f["stored"], 0) + 1
                prog.setdefault("errors", {})[f["stored"]] = err
                if n >= 3:
                    prog["files"][f["stored"]] = "failed"
                    job.pop("retry", None)
                    try:
                        ship({"type": ITEM_TEXT, "text_item": {"text": f"⚠ {f['name']} 发送失败：{err[:80]}"}})
                    except NetDown:
                        pass
                save()
                if n < 3:
                    return  # 下一轮再试
            save()
        results = [{"name": f["name"], "size": f["size"], "sha256": f["sha256"],
                    "status": prog["files"].get(f["stored"], "sent"),
                    **({"error": prog.get("errors", {}).get(f["stored"])}
                       if prog["files"].get(f["stored"]) == "failed" else {})} for f in job["files"]]
        ok_all = all(r["status"] == "sent" for r in results) and "text" not in prog.get("errors", {})
        ledger_append({"dir": "out", "job": job["id"], "agent": job.get("agent"),
                       "project": job.get("project"), "note": job.get("note"),
                       "files": results, "status": "sent" if ok_all else "partial_or_failed"})
        log("INFO", f"outbox job {job['id']} files={len(results)} ok={ok_all}")
        self.mark("last_outbound_at", iso())
        if ok_all:
            subprocess.run(["/bin/rm", "-rf", jdir])
        else:
            ensure_dir(OUTBOX_FAILED_DIR)
            os.replace(jdir, os.path.join(OUTBOX_FAILED_DIR, os.path.basename(jdir)))

    # -- 回执累计
    def _pend(self, man: dict, counts: dict) -> None:
        p = self.pending
        if p is None or p["dir"] != man["dir"]:
            if p is not None:
                self._flush_locked()
            p = self.pending = {"dir": man["dir"], "batch_id": man["batch_id"],
                                "label": man["label"], "n": 0, "dup": 0,
                                "unsupported": 0, "failed": 0, "undec": 0, "big": 0, "big_bytes": 0}
        for k in ("n", "dup", "unsupported", "failed", "undec", "big", "big_bytes"):
            p[k] += counts.get(k, 0)

    def _flush_locked(self) -> None:
        p, self.pending = self.pending, None
        if not p:
            return
        man = self.inbox.load_man(p["dir"]) or {"items": []}
        where = f"#{p['label']}" if p["label"] else "未归类"
        msg = f"已收 {p['n']} 条 → {p['batch_id']} {where}（本批累计 {count_items(man)} 条）"
        if p["label"]:
            msg += "\n" + project_note(man.get("project") or {})
        extra = []
        if p["dup"]:
            extra.append(f"{p['dup']} 条重复已跳过")
        if p["unsupported"]:
            extra.append(f"{p['unsupported']} 条不支持类型，原始数据已存档")
        if p["failed"]:
            extra.append(f"{p['failed']} 条下载失败，原始数据已存档")
        if p.get("undec"):
            extra.append(f"{p['undec']} 个文件解不开（微信给的密钥对不上），请压缩成 zip 再发")
        if extra:
            msg += "\n⚠ " + "；".join(extra)
        if p.get("big"):
            msg += f"\n⬇ {p['big']} 个大文件（{human(p['big_bytes'])}）正在后台下载，下完再告诉你"
        self.send_text(msg)

    def flusher(self) -> None:
        while not self.stop.is_set():
            time.sleep(1)
            with self.lock:
                if self.pending and time.time() - self.last_inbound >= RECEIPT_QUIET_SEC:
                    self._flush_locked()
                if self.inbox.expire_if_idle():
                    self.persist()
            if time.time() - getattr(self, "_archived_at", 0) > 3600:
                self._archived_at = time.time()
                try:
                    n = archive_old()
                    if n:
                        log("INFO", f"archived {n} batch(es)")
                except Exception as e:  # noqa: BLE001
                    log("WARN", f"archive failed {type(e).__name__}")

    # -- 消息处理
    def handle(self, msg: dict) -> None:
        if msg.get("message_type") == 2:  # bot 自己发出的
            return
        mid = str(msg.get("message_id") or msg.get("seq") or "")
        if mid and mid in self.seen_set:
            log("INFO", f"duplicate delivery skipped mid={mid}")
            return
        clean = {k: v for k, v in msg.items() if k != "context_token"}
        if msg.get("from_user_id") != self.st.get("owner_user_id"):
            rej = os.path.join(STATE_DIR, "rejected")
            ensure_dir(rej)
            atomic_json(os.path.join(rej, f"{int(time.time() * 1000)}.json"), clean)
            log("WARN", "message from non-owner archived to rejected/, not replied")
            self._remember(mid)
            return
        self.st["ctx_used"] = 0          # 用户每开口一次，回复配额重新算
        self.quota_noticed = False
        if msg.get("context_token"):
            self._save_ctx(msg["context_token"])
        self.last_inbound = time.time()
        self.st["last_inbound_at"] = iso()
        items = list(msg.get("item_list") or [])

        # 标签 / 指令：首个条目是以 # 开头的文字
        first_text = ""
        if items and items[0].get("type") == ITEM_TEXT:
            first_text = ((items[0].get("text_item") or {}).get("text") or "").strip()
        # 剪贴板桥：#贴 文字 → Mac 剪贴板，不入库
        if first_text[:2] in ("#贴", "＃贴"):
            body = first_text[2:].strip()
            self._remember(mid)
            self.persist()
            if not body:
                self.send_text("用法：#贴 后面接要放进 Mac 剪贴板的文字")
                return
            ok = set_clipboard(body)
            ledger_append({"dir": "clip", "message_id": mid, "chars": len(body), "ok": ok})
            self.send_text(f"已放进 Mac 剪贴板（{len(body)} 字）" if ok else "放进剪贴板失败")
            return
        # 唤醒：单条的「收到」「ok」「👌」、纯表情、一两个字，只用来续窗口，不当资料入库（见 is_wake）
        if len(items) == 1 and items[0].get("type") == ITEM_TEXT and not items[0].get("ref_msg") \
                and is_wake(first_text):
            self._remember(mid)
            self.persist()
            n = outbox_count()
            ledger_append({"dir": "wake", "message_id": mid, "outbox_pending": n})
            self.send_text(f"窗口已打开，正在补发 {n} 件" if n else "在，窗口已续 24 小时")
            return
        tagged = is_tag(first_text)
        if tagged:
            head, _, rest = first_text.partition("\n")
            tag = head[1:].strip()
            if tag in ("结束", "end", "END"):
                self._flush_locked()
                man = self.inbox.end_current()
                self._remember(mid)
                self.persist()
                self.send_text(f"已封批 {man['batch_id']}（共 {count_items(man)} 条）"
                               if man else "当前没有进行中的批次")
                return
            if tag in ("状态", "status"):
                self._remember(mid)
                self.persist()
                self.send_text(self.status_line())
                return
            self._flush_locked()
            prev, man = self.inbox.start_labeled(tag, head)
            man["items"].append({"seq": 0, "kind": "label", "text": head,
                                 "received_at": iso(), "message_id": mid})
            self.inbox.save_man(man)
            note = (f"已开批 {man['batch_id']} #{man['label']}，"
                    f"之后 {BATCH_IDLE_SEC // 60} 分钟内（从最后一条算起）转来的都归入此批\n"
                    + project_note(man.get("project") or {}))
            if prev:
                note = f"上一批 {prev['batch_id']} 已封（{count_items(prev)} 条）。\n" + note
            self.send_text(note)
            items = ([{"type": ITEM_TEXT, "text_item": {"text": rest.strip()}}]
                     if rest.strip() else []) + items[1:]
            if not items:
                self._remember(mid)
                self.persist()
                return
            man = self.inbox.current()
        else:
            man = self.inbox.target_for_content()

        raw_name = f"raw/msg_{mid or int(time.time() * 1000)}.json"
        atomic_json(os.path.join(INBOX, man["dir"], raw_name), clean)
        counts = {"n": 0, "dup": 0, "unsupported": 0, "failed": 0}
        if not items:
            items_iter = [None]
        else:
            items_iter = items
        for idx, it in enumerate(items_iter):
            if it is None:
                entry = {"seq": self._next_seq(man), "kind": "unsupported",
                         "status": "unsupported", "received_at": iso(),
                         "message_id": mid, "raw": raw_name, "error": "消息没有任何条目"}
            else:
                entry = self.store_item(man, it, idx, mid, raw_name)
            man["items"].append(entry)
            if entry["status"] == "duplicate":
                counts["dup"] += 1
            else:
                counts["n"] += 1
                if entry.get("reason") == "key_mismatch":
                    counts["undec"] = counts.get("undec", 0) + 1
                elif entry["status"] == "downloading":
                    counts["big"] = counts.get("big", 0) + 1
                    counts["big_bytes"] = counts.get("big_bytes", 0) + (entry.get("size_declared") or 0)
                elif entry["status"] in ("unsupported", "failed"):
                    counts[entry["status"]] += 1
            self.inbox.save_man(man)
            if entry["status"] == "downloading":           # 清单落盘之后再排队：后台线程要靠清单找到这一条
                self.queue_download(man["dir"], entry)
        self._pend(man, counts)
        self._remember(mid)
        self.persist()
        new = man["items"][-len(items_iter):]
        ledger_append({"dir": "in", "batch": man["batch_id"], "batch_dir": man["dir"],
                       "label": man["label"], "message_id": mid,
                       "items": [{k: e.get(k) for k in ("seq", "kind", "status", "file",
                                                         "size", "sha256")} for e in new]})
        log("INFO", f"stored mid={mid} batch={man['batch_id']} types="
                    f"{','.join(str((i or {}).get('type')) for i in items_iter)}")

    def _remember(self, mid: str) -> None:
        if mid:
            self.seen.append(mid)
            self.seen_set.add(mid)

    @staticmethod
    def _next_seq(man: dict) -> int:
        return max([i.get("seq", 0) for i in man["items"]] + [0]) + 1

    def store_item(self, man: dict, it: dict, idx: int, mid: str, raw_name: str,
                   cipher: str | None = None, seq: int | None = None) -> dict:
        """cipher：后台下好的密文文件；seq：沿用原来那一条的序号。"""
        seq = seq or self._next_seq(man)
        t = it.get("type")
        kind = KIND_NAME.get(t, "unsupported")
        bdir = os.path.join(INBOX, man["dir"])
        e: dict = {"seq": seq, "kind": kind, "received_at": iso(), "message_id": mid,
                   "item_index": idx, "raw": raw_name, "status": "ok"}
        ts = it.get("create_time_ms")
        if ts:
            e["item_create_time"] = iso(dt.datetime.fromtimestamp(ts / 1000).astimezone())
        try:
            if kind == "text":
                text = (it.get("text_item") or {}).get("text") or ""
                body = text
                ref = it.get("ref_msg")
                if ref:
                    qt = ref.get("title") or ((ref.get("message_item") or {})
                                              .get("text_item") or {}).get("text") or ""
                    e["quote"] = qt
                    body = f"> 引用：{qt}\n\n{text}"
                fname = f"{seq:03d}_文字.md"
                atomic_write(os.path.join(bdir, fname), (body + "\n").encode())
                e.update(file=fname, chars=len(text))
                e.update(self._hash(bdir, fname))
                return self._dedupe(man, e, bdir)
            if kind == "unsupported":
                e["status"] = "unsupported"
                e["error"] = f"未知条目类型 type={t}"
                return e
            sub = it.get(f"{kind}_item") or {}
            media = sub.get("media") or {}
            key = parse_aes_key(it, kind)
            if kind == "file":
                e["original_name"] = sub.get("file_name") or f"{seq:03d}_文件.bin"
            url = media_url(media, self.st.get("cdn_base", CDN_BASE_DEFAULT))
            if cipher is None:
                try:
                    if int(sub.get("len") or 0) > INLINE_MAX:
                        check_url(url)
                        raise TooBig(int(sub["len"]))
                    cipher = fetch_bytes(url)
                except TooBig as big:
                    e.update(status="downloading", size_declared=big.args[0])
                    return e
            if kind == "file":
                fname = unique_name(bdir, sanitize_name(e["original_name"], 120))
            elif kind == "image":
                fname = f"{seq:03d}_图片"
            elif kind == "voice":
                fname = f"{seq:03d}_语音.silk"
                e["voice_encode_type"] = sub.get("encode_type")
                e["voice_playtime_ms"] = sub.get("playtime")
                if sub.get("text"):
                    e["voice_text_by_wechat"] = sub["text"]
            else:
                fname = f"{seq:03d}_视频.mp4"
            out = os.path.join(bdir, fname)
            if key:
                decrypt_to(cipher, key, out)
            elif isinstance(cipher, str):
                shutil.copyfile(cipher, out)
            else:
                atomic_write(out, cipher)
            if kind == "image":
                with open(out, "rb") as f:
                    ext = image_ext(f.read(16))
                final = unique_name(bdir, fname + ext)
                os.replace(out, os.path.join(bdir, final))
                fname = final
            e["file"] = fname
            e.update(self._hash(bdir, fname))
            if kind == "file":
                if sub.get("md5"):
                    e["md5_declared"] = sub["md5"]
                    e["md5_match"] = _digest(os.path.join(bdir, fname), "md5") == sub["md5"].lower()
                if sub.get("len"):
                    e["len_declared"] = int(sub["len"])
                    e["len_match"] = int(sub["len"]) == e["size"]
            return self._dedupe(man, e, bdir)
        except Exception as ex:  # noqa: BLE001
            e["status"] = "failed"
            e["error"] = f"{type(ex).__name__}: {ex}"[:300]
            if "解密" in str(ex):
                # 实测（2026-12-13，一个 dwg）：密文完整，但微信给的密钥对不上；zip 等同来源文件正常
                e["reason"] = "key_mismatch"
            log("ERROR", f"item failed mid={mid} kind={kind} {type(ex).__name__}")
            return e

    @staticmethod
    def _hash(bdir: str, fname: str) -> dict:
        p = os.path.join(bdir, fname)
        return {"size": os.path.getsize(p), "sha256": _digest(p, "sha256")}

    @staticmethod
    def _dedupe(man: dict, e: dict, bdir: str) -> dict:
        for old in man["items"]:
            if old.get("status") == "ok" and old.get("kind") == e["kind"] \
                    and old.get("sha256") == e.get("sha256"):
                try:
                    os.unlink(os.path.join(bdir, e["file"]))
                except FileNotFoundError:
                    pass
                e["status"] = "duplicate"
                e["duplicate_of"] = old["seq"]
                e.pop("file", None)
                return e
        return e

    # -- 大文件后台下载
    def queue_download(self, batch_dir: str, e: dict) -> None:
        d = os.path.join(DOWNLOAD_DIR, f"{e['message_id']}-{e['item_index']}")
        ensure_dir(d)
        atomic_json(os.path.join(d, "job.json"), {
            "dir": batch_dir, "seq": e["seq"], "raw": e["raw"], "message_id": e["message_id"],
            "item_index": e["item_index"], "size": e.get("size_declared"), "queued_at": iso()})
        self.dl_wake.set()

    def download_jobs(self) -> list[tuple[str, dict]]:
        try:
            ds = [os.path.join(DOWNLOAD_DIR, x) for x in os.listdir(DOWNLOAD_DIR)]
        except FileNotFoundError:
            return []
        js = [(d, read_json(os.path.join(d, "job.json"), None)) for d in ds]
        return sorted([x for x in js if x[1]], key=lambda x: x[1]["queued_at"])

    def download_status(self) -> dict:
        """给中台看的：几个在下、下了多少（不含文件名）。"""
        js, cur = self.download_jobs(), self.dl
        return {"n": len(js), "got": cur.got() if cur else 0, "total": cur.total if cur else 0}

    def download_loop(self) -> None:
        while not self.stop.is_set():
            js = self.download_jobs()
            if not js:
                self.dl_wake.wait(5)                       # refetch 是另一个进程投的单，所以也定时看一眼
                self.dl_wake.clear()
                continue
            d, job = js[0]
            try:
                self.download_one(d, job)
            except InterruptedError:
                return
            except Exception as ex:  # noqa: BLE001
                log("ERROR", f"download job error {type(ex).__name__}: {ex}"[:200])
                self.stop.wait(30)

    def download_one(self, d: str, job: dict) -> None:
        """下一个大文件，收尾时改清单里那一条、发微信。失败也给结论。"""
        with self.lock:
            man = self.inbox.load_man(job["dir"])
            old = next((x for x in (man or {}).get("items", []) if x.get("seq") == job["seq"]
                        and x.get("message_id") == job["message_id"]), None)
            if not old or old.get("status") not in ("downloading", "failed"):
                shutil.rmtree(d, ignore_errors=True)       # 已经有结果了，或批次不在了
                return
            if old["status"] == "failed":                  # refetch
                old["status"] = "downloading"
                for k in ("error", "reason"):
                    old.pop(k, None)
                self.inbox.save_man(man)
        raw = read_json(os.path.join(INBOX, job["dir"], job["raw"]), {})
        t0, e = time.time(), None
        try:
            it = raw_item(raw, job["item_index"])
            kind = KIND_NAME[it["type"]]
            url = media_url((it.get(f"{kind}_item") or {}).get("media") or {}, self.st.get("cdn_base", CDN_BASE_DEFAULT))
            self.dl = Download(url, d, self.stop)
            had = self.dl.got()
            log("INFO", f"download start mid={job['message_id']} had={had}")
            cipher = self.dl.run()
            with self.lock:                                 # 收尾和收消息轮流改清单
                man = self.inbox.load_man(job["dir"])
                e = self.store_item(man, it, job["item_index"], job["message_id"], job["raw"], cipher, job["seq"])
        except InterruptedError:
            raise
        except Exception as ex:  # noqa: BLE001
            why = "链接过期了，请在微信里重新发一次" if isinstance(ex, Expired) and not isinstance(ex, NoResume) else str(ex) or type(ex).__name__
            e = {**old, "status": "failed", "error": f"大文件下载失败：{why}"[:300]}
        finally:
            size, self.dl = (self.dl.total if self.dl else 0) or job.get("size") or 0, None
        with self.lock:
            man = self.inbox.load_man(job["dir"])
            e["received_at"] = old["received_at"]
            if e["status"] == "ok":
                e["downloaded_at"] = iso()
            man["items"] = [e if x.get("seq") == job["seq"] and x.get("message_id") == job["message_id"] else x
                            for x in man["items"]]
            self.inbox.save_man(man)
            shutil.rmtree(d, ignore_errors=True)
            self.persist()
        ledger_append({"dir": "in", "batch": man["batch_id"], "batch_dir": man["dir"], "label": man["label"],
                       "message_id": job["message_id"], "late": True,
                       "items": [{k: e.get(k) for k in ("seq", "kind", "status", "file", "size", "sha256")}]})
        sec = time.time() - t0
        log("INFO" if e["status"] != "failed" else "ERROR",
            f"download end mid={job['message_id']} status={e['status']} size={size} sec={sec:.0f}")
        name = e.get("original_name") or {"video": "视频", "image": "图片"}.get(e["kind"], "文件")
        where = f"{man['batch_id']} " + (f"#{man['label']}" if man["label"] else "未归类")
        if e["status"] == "ok":
            warn = "\n⚠ 和微信登记的 md5 对不上，用之前先打开看看" if e.get("md5_match") is False or e.get("len_match") is False else ""
            msg = f"⬇ 下载完成：{name}（{human(e['size'])}）→ {where}{warn}"
        elif e["status"] == "duplicate":
            msg = f"⬇ {name} 和这批里已有的一样，没有另存 → {where}"
        elif e.get("reason") == "key_mismatch":
            msg = f"⚠ {name} 解不开（微信给的密钥对不上），请压缩成 zip 再发"
        else:
            msg = f"⚠ {name} 没下成：{e.get('error', '').split('：', 1)[-1]}"
        self.send_text(msg)

    def status_line(self) -> str:
        st = self.st
        cur = st.get("current_batch")
        curs = f"当前批次 {cur['dir']}" if cur else "无进行中批次"
        return (f"收件箱在线 v{VERSION}｜最近轮询 {st.get('last_poll_ok_at', '-')}｜"
                f"最近收到 {st.get('last_inbound_at', '-')}｜{curs}" + self._dl_line())

    def _dl_line(self) -> str:
        s = self.download_status()
        if not s["n"]:
            return ""
        pct = f"，当前 {s['got'] * 100 // s['total']}%（{human(s['got'])}/{human(s['total'])}）" if s["total"] else ""
        return f"｜正在下载 {s['n']} 个大文件{pct}"

    # -- 主循环
    def wait_relogin(self, stale_tok: str) -> None:
        for _ in range(60):  # 最多等 1 小时；期间若重新登录则立即恢复
            if self.stop.wait(60):
                return
            fresh = load_state()
            with self.lock:
                for k in ("bot_id", "owner_user_id", "api_base", "get_updates_buf"):
                    if k in fresh:
                        self.st[k] = fresh[k]
            tok = kc_get(self.st["bot_id"])
            if tok and tok != stale_tok:
                return

    def run(self) -> None:
        threading.Thread(target=self.flusher, daemon=True).start()
        threading.Thread(target=self.outbox_loop, args=("small",), daemon=True).start()
        threading.Thread(target=self.outbox_loop, args=("big",), daemon=True).start()
        threading.Thread(target=self.download_loop, daemon=True).start()
        try:
            self.token = self.load_token()
            if self.token:
                api_post(self.st.get("api_base", API_BASE_DEFAULT), "ilink/bot/msg/notifystart",
                         {"base_info": base_info()}, self.token, timeout=10)
        except Exception as e:  # noqa: BLE001
            log("WARN", f"notifystart failed {type(e).__name__}")
        log("INFO", f"daemon started v{VERSION} ref={REF_PLUGIN_VERSION}")
        self.persist()  # 启动即写公开状态
        fails = 0
        while not self.stop.is_set():
            if not self.token:
                self.token = self.load_token()
                if not self.token:
                    self.stop.wait(60)
                    continue
            api = self.st.get("api_base", API_BASE_DEFAULT)
            try:
                resp = api_post(api, "ilink/bot/getupdates",
                                {"get_updates_buf": self.st.get("get_updates_buf", ""),
                                 "base_info": base_info()},
                                self.token, timeout=LONG_POLL_SEC + 5)
            except (socket.timeout, TimeoutError):
                self.mark("last_poll_ok_at", iso())
                continue
            except Exception as e:  # noqa: BLE001
                fails += 1
                log("WARN", f"getupdates error {type(e).__name__} ({fails})")
                self.mark("last_poll_error_at", iso())
                self.stop.wait(30 if fails >= 3 else 2)
                continue
            err = resp.get("errcode") or resp.get("ret")
            if err:
                if err == STALE_TOKEN_ERRCODE:
                    log("ERROR", "bot token stale (-14)")
                    with self.lock:
                        self.st["login_state"] = "stale"
                        self.st["login_stale_at"] = iso()
                        self.persist()
                    self.alert_once("stale", "微信收件箱",
                                    "bot 登录已失效，需要重新扫码绑定。")
                    self.wait_relogin(self.token or "")
                    self.token = kc_get(self.st["bot_id"])
                    continue
                fails += 1
                log("WARN", f"getupdates api error code={err} ({fails})")
                self.mark("last_poll_error_at", iso())
                self.stop.wait(30 if fails >= 3 else 2)
                continue
            fails = 0
            msgs = resp.get("msgs") or []
            with self.lock:
                if self.st.get("login_state") != "ok":
                    self.st["login_state"] = "ok"
                    self.alerted.discard("stale")
                for m in msgs:
                    try:
                        self.handle(m)
                    except Exception as e:  # noqa: BLE001
                        # 最后防线：处理失败也要存档原始消息并回执，绝不静默丢弃
                        log("ERROR", f"handle failed {type(e).__name__}")
                        try:
                            fb = os.path.join(INBOX, "_处理失败")
                            ensure_dir(fb)
                            atomic_json(os.path.join(fb, f"{int(time.time() * 1000)}.json"),
                                        {k: v for k, v in m.items() if k != "context_token"})
                            self.send_text("⚠ 有 1 条消息处理出错，原始数据已存入 _处理失败/")
                        except Exception:  # noqa: BLE001
                            pass
                # 消息落盘后再推进游标：崩溃时宁可重收（靠 message_id 去重），不丢
                if resp.get("get_updates_buf"):
                    self.st["get_updates_buf"] = resp["get_updates_buf"]
                self.st["last_poll_ok_at"] = iso()
                self.persist()

    def shutdown(self, *_):
        self.stop.set()
        log("INFO", "daemon stopping")
        with self.lock:
            self._flush_locked()
            self.persist()
        if os.environ.get("WXINTAKE_NOTIFY_STOP", "1") == "1":
            try:
                if self.token:
                    api_post(self.st.get("api_base", API_BASE_DEFAULT),
                             "ilink/bot/msg/notifystop", {"base_info": base_info()},
                             self.token, timeout=5)
            except Exception:  # noqa: BLE001
                pass
        os._exit(0)


def cmd_run(args) -> int:
    ensure_dir(STATE_DIR)
    lf = open(LOCK_FILE, "a+")
    try:
        fcntl.flock(lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("已有一个收件进程在运行。", file=sys.stderr)
        return 1
    lf.seek(0)
    lf.truncate()
    lf.write(str(os.getpid()))
    lf.flush()
    d = Daemon()
    signal.signal(signal.SIGTERM, d.shutdown)
    signal.signal(signal.SIGINT, d.shutdown)
    d.run()
    return 0


def cmd_status(args) -> int:
    st = load_state()
    if not st.get("bot_id"):
        print("未绑定")
        return 1
    running = False
    try:
        with open(LOCK_FILE, "a+") as lf:
            try:
                fcntl.flock(lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(lf, fcntl.LOCK_UN)
            except BlockingIOError:
                running = True
    except OSError:
        pass
    out = {k: st.get(k) for k in ("bot_id", "login_state", "credential_state", "logged_in_at",
                                  "last_poll_ok_at", "last_poll_error_at", "last_inbound_at",
                                  "last_receipt_ok", "last_receipt_error", "current_batch")}
    out["running"] = running
    ca = st.get("ctx_at")
    out["reply_window_open"] = bool(ca and time.time() - ca < WINDOW_SEC)
    out["reply_window_left_h"] = round((WINDOW_SEC - (time.time() - ca)) / 3600, 1) if ca else None
    out["outbox_pending"] = outbox_count()
    out["keychain_has_token"] = bool(kc_get(st["bot_id"]))
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def cmd_logout(args) -> int:
    st = load_state()
    if st.get("bot_id") and kc_delete(st["bot_id"]):
        print("已删除钥匙串凭据。")
    st["login_state"] = "logged_out"
    save_state(st)
    return 0


def find_project_root(start: str) -> str | None:
    d = os.path.abspath(start)
    while True:
        if os.path.isfile(os.path.join(d, "AGENTS.md")) and d != HOME:
            return d
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def cmd_pull(args) -> int:
    """读取层的确定性部分：把属于本项目的批次原件复制进 input/wechat/<批次>/（只复制、幂等）。"""
    import argparse
    ap = argparse.ArgumentParser(prog="wxintake.py pull")
    ap.add_argument("--project", default="", help="项目根目录（默认从当前目录往上找 AGENTS.md）")
    ap.add_argument("--batch", action="append", default=[],
                    help="把指定批次（批次号或目录名）归入本项目，用于未匹配或有歧义的批次")
    ap.add_argument("--include-processed", action="store_true")
    ap.add_argument("--unmatched", action="store_true",
                    help="列出未归类批次的明细（默认只报数量；用户提到时才用）")
    a = ap.parse_args(args)
    root = os.path.abspath(os.path.expanduser(a.project)) if a.project \
        else find_project_root(os.getcwd())
    root = os.path.realpath(root) if root else root
    if not root or not os.path.isfile(os.path.join(root, "AGENTS.md")):
        print("找不到项目根（需要有 AGENTS.md 的文件夹），请用 --project 指定。", file=sys.stderr)
        return 2
    inbox = Inbox({})
    report = {"project": root, "batches": [], "unmatched_count": 0}
    if a.unmatched:
        report["unmatched"] = []
    with index_lock():
        idx = inbox._index()
    rows = idx["batches"]
    picked = []
    for b in rows:
        if a.batch:
            if b["batch_id"] in a.batch or b["dir"] in a.batch:
                picked.append(b)
        elif b.get("ignored") or b.get("archived"):
            continue
        elif b.get("project_root") == root and (a.include_processed or not b.get("processed")):
            picked.append(b)
        elif is_unmatched(b, fresh_only=not a.unmatched):
            report["unmatched_count"] += 1
            if a.unmatched:
                report["unmatched"].append({"batch_id": b["batch_id"], "dir": b["dir"],
                                            "label": b["label"], "items": b["item_count"],
                                            "opened_at": b["opened_at"]})
    if report["unmatched_count"] and not a.unmatched:
        report["note"] = (f"另有 {report['unmatched_count']} 个未归类批次。不要主动追问用户；"
                          "用户提到时再用 --unmatched 查看。")
    for b in picked:
        man = inbox.load_man(b["dir"])
        if not man:
            continue
        if a.batch and (man.get("project") or {}).get("root") != root:
            if man["status"] != "sealed":
                print(f"批次 {b['batch_id']} 仍在接收中，封批后再归入。", file=sys.stderr)
                continue
            man["project"] = {"match": "manual", "root": root, "name": os.path.basename(root)}
            inbox.save_man(man)
        src_dir = os.path.join(INBOX, b["dir"])
        dst_dir = os.path.join(root, "input", "wechat", b["dir"])
        os.makedirs(dst_dir, exist_ok=True)
        copied, skipped, conflicts, failed, coming = [], [], [], [], []
        for it in man["items"]:
            if it.get("status") != "ok" or not it.get("file"):
                if it.get("status") == "downloading":
                    coming.append({"seq": it["seq"], "name": it.get("original_name"), "size": it.get("size_declared")})
                if it.get("status") in ("failed", "unsupported"):
                    failed.append({"seq": it["seq"], "kind": it["kind"], "error": it.get("error")})
                continue
            s_path, d_path = os.path.join(src_dir, it["file"]), os.path.join(dst_dir, it["file"])
            if os.path.exists(d_path):
                if _digest(d_path, "sha256") == it["sha256"]:
                    skipped.append(it["file"])
                else:
                    conflicts.append(it["file"])  # 不覆盖，报告
                continue
            subprocess.run(["/bin/cp", "-p", s_path, d_path], check=True)
            copied.append(it["file"])
        atomic_json(os.path.join(dst_dir, "manifest.json"), man)
        with index_lock():
            idx = inbox._index()
            for r in idx["batches"]:
                if r["dir"] == b["dir"]:
                    r["copied_to"], r["copied_at"] = dst_dir, iso()
                    r["project"], r["project_root"] = os.path.basename(root), root
            atomic_json(batch_index_path(), idx)
        texts = [{"seq": it["seq"], "file": it["file"]} for it in man["items"]
                 if it.get("kind") == "text" and it.get("status") == "ok"]
        voices = [{"seq": it["seq"], "file": it.get("file"),
                   "wechat_text": it.get("voice_text_by_wechat")}
                  for it in man["items"] if it.get("kind") == "voice"]
        report["batches"].append({
            "batch_id": man["batch_id"], "label": man["label"], "status": man["status"],
            "opened_at": man["opened_at"], "dest": dst_dir, "copied": copied,
            "already_there": skipped, "conflicts": conflicts, "failed_or_unsupported": failed,
            **({"still_downloading": coming, "note": "还有大文件在下载，下完再 pull 一次"} if coming else {}),
            "texts": texts, "voices": voices, "known_losses": man.get("known_losses")})
        ledger_append({"dir": "pull", "batch": man["batch_id"], "project": root,
                       "copied": len(copied), "conflicts": len(conflicts)})
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if any(b["conflicts"] for b in report["batches"]) else 0


def is_unmatched(b: dict, fresh_only: bool = True) -> bool:
    """待分拣：已封批、有内容、没对上项目、没处理也没忽略；fresh_only 时只算最近 UNMATCHED_DAYS 天的。"""
    if b.get("project_root") or b.get("processed") or b.get("ignored") or b.get("archived"):
        return False
    if b.get("status") != "sealed" or not b.get("item_count"):
        return False
    if fresh_only:
        try:
            age = time.time() - dt.datetime.fromisoformat(b["opened_at"]).timestamp()
        except (KeyError, ValueError):
            return True
        return age < UNMATCHED_DAYS * 86400
    return True


def _mark(args, fields: dict, verb: str) -> int:
    if not args:
        print(f"用法：wxintake.py {verb} <批次号…>", file=sys.stderr)
        return 2
    n = 0
    with index_lock():
        idx = Inbox({})._index()
        for r in idx["batches"]:
            if r["batch_id"] in args or r["dir"] in args:
                r.update(fields)
                n += 1
        atomic_json(batch_index_path(), idx)
    ledger_append({"dir": verb, "batches": args})
    return n


def cmd_refetch(args) -> int:
    """把批次里下载失败的重新排进后台下载（密钥对不上的不算：重下也解不开）。"""
    if len(args) != 1:
        print("用法：wxintake.py refetch <批次号>", file=sys.stderr)
        return 2
    n = 0
    for r in Inbox({})._index()["batches"]:
        if args[0] not in (r["batch_id"], r["dir"]):
            continue
        for e in (Inbox({}).load_man(r["dir"]) or {}).get("items", []):
            if e.get("status") != "failed" or "下载失败" not in (e.get("error") or "") or e.get("item_index") is None:
                continue
            d = os.path.join(DOWNLOAD_DIR, f"{e['message_id']}-{e['item_index']}")
            ensure_dir(d)
            atomic_json(os.path.join(d, "job.json"), {
                "dir": r["dir"], "seq": e["seq"], "raw": e["raw"], "message_id": e["message_id"],
                "item_index": e["item_index"], "size": e.get("size_declared"), "queued_at": iso()})
            n += 1
    print(f"已排进后台下载 {n} 个，下完微信会告诉你" if n else "这批没有能重新下的")
    return 0 if n else 1


def cmd_skip(args) -> int:
    n = _mark(args, {"ignored": True, "ignored_at": iso()}, "skip")
    print(f"已忽略 {n} 个批次（文件保留，{ARCHIVE_DAYS} 天后归档）")
    return 0 if n else 1


def cmd_assign(args) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="wxintake.py assign")
    ap.add_argument("batch")
    ap.add_argument("--project", required=True)
    a = ap.parse_args(args)
    root = os.path.realpath(os.path.expanduser(a.project))
    if not os.path.isfile(os.path.join(root, "AGENTS.md")):
        print("项目根要有 AGENTS.md", file=sys.stderr)
        return 2
    inbox = Inbox({})
    with index_lock():
        rows = inbox._index()["batches"]
    row = next((r for r in rows if a.batch in (r["batch_id"], r["dir"])), None)
    if not row:
        print("找不到这个批次", file=sys.stderr)
        return 1
    man = inbox.load_man(row["dir"])
    if not man or man["status"] != "sealed":
        print("批次仍在接收中，封批后再归入。", file=sys.stderr)
        return 1
    man["project"] = {"match": "manual", "root": root, "name": os.path.basename(root)}
    inbox.save_man(man)
    ledger_append({"dir": "assign", "batch": man["batch_id"], "project": root})
    print(f"批次 {man['batch_id']} 已归给 {os.path.basename(root)}（该项目下次 pull 时复制）")
    return 0


def archive_old(days: int = ARCHIVE_DAYS) -> int:
    """已处理 / 已忽略超过 days 天的批次移进 _归档/年-月/；索引保留记录、改指新位置。文件不删。"""
    cutoff = time.time() - days * 86400
    n = 0
    with index_lock():
        idx = Inbox({})._index()
        for r in idx["batches"]:
            if r.get("archived") or not (r.get("processed") or r.get("ignored")):
                continue
            when = r.get("processed_at") or r.get("ignored_at")
            try:
                if dt.datetime.fromisoformat(when).timestamp() > cutoff:
                    continue
            except (TypeError, ValueError):
                continue
            src = os.path.join(INBOX, r["dir"])
            if not os.path.isdir(src):
                continue
            sub = os.path.join(ARCHIVE_DIR, r["opened_at"][:7])
            os.makedirs(os.path.join(INBOX, sub), exist_ok=True)
            dst_rel = os.path.join(sub, os.path.basename(r["dir"]))
            os.replace(src, os.path.join(INBOX, dst_rel))
            man_p = os.path.join(INBOX, dst_rel, "manifest.json")
            man = read_json(man_p, None)
            if man:
                man["dir"] = dst_rel
                atomic_json(man_p, man)
            r["dir"], r["archived"] = dst_rel, True
            n += 1
        if n:
            atomic_json(batch_index_path(), idx)
    return n


def cmd_archive(args) -> int:
    print(f"已归档 {archive_old()} 个批次")
    return 0


def cmd_done(args) -> int:
    if not args:
        print("用法：wxintake.py done <批次号…>", file=sys.stderr)
        return 2
    for r in Inbox({})._index()["batches"]:
        if r["batch_id"] in args or r["dir"] in args:
            n = sum(i.get("status") == "downloading" for i in (Inbox({}).load_man(r["dir"]) or {}).get("items", []))
            if n:
                print(f"批次 {r['batch_id']} 还有 {n} 个大文件在下载，下完再 pull、再标记。", file=sys.stderr)
                return 1
    n = 0
    with index_lock():
        idx = Inbox({})._index()
        for r in idx["batches"]:
            if r["batch_id"] in args or r["dir"] in args:
                r["processed"], r["processed_at"] = True, iso()
                n += 1
        atomic_json(batch_index_path(), idx)
    ledger_append({"dir": "done", "batches": args})
    print(f"已标记 {n} 个批次为已处理")
    return 0 if n else 1


def cmd_install(args) -> int:
    py = "/opt/homebrew/bin/python3" if os.path.exists("/opt/homebrew/bin/python3") \
        else sys.executable
    ensure_dir(STATE_DIR)
    plist = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>{LAUNCHD_LABEL}</string>
  <key>ProgramArguments</key><array>
    <string>{py}</string><string>{os.path.abspath(__file__)}</string><string>run</string>
  </array>
  <key>EnvironmentVariables</key><dict><key>PYTHONDONTWRITEBYTECODE</key><string>1</string></dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>ProcessType</key><string>Background</string>
  <key>StandardErrorPath</key><string>{os.path.join(STATE_DIR, "stderr.log")}</string>
  <key>StandardOutPath</key><string>/dev/null</string>
</dict></plist>
"""
    os.makedirs(os.path.dirname(LAUNCHD_PLIST), exist_ok=True)
    atomic_write(LAUNCHD_PLIST, plist.encode(), 0o644)
    uid = os.getuid()
    subprocess.run(["/bin/launchctl", "bootout", f"gui/{uid}/{LAUNCHD_LABEL}"],
                   capture_output=True)
    r = subprocess.run(["/bin/launchctl", "bootstrap", f"gui/{uid}", LAUNCHD_PLIST],
                       capture_output=True, text=True)
    if r.returncode != 0:
        print(f"launchctl bootstrap 失败：{r.stderr.strip()}", file=sys.stderr)
        return 1
    print(f"已装为开机常驻服务 {LAUNCHD_LABEL}")
    return 0


def cmd_uninstall(args) -> int:
    subprocess.run(["/bin/launchctl", "bootout", f"gui/{os.getuid()}/{LAUNCHD_LABEL}"],
                   capture_output=True)
    try:
        os.unlink(LAUNCHD_PLIST)
    except FileNotFoundError:
        pass
    print("已卸载常驻服务（收件箱、凭据保留）")
    return 0


def main(argv: list[str]) -> int:
    cmds = {"login": cmd_login, "run": cmd_run, "status": cmd_status, "logout": cmd_logout,
            "send": cmd_send, "pull": cmd_pull, "done": cmd_done, "skip": cmd_skip, "refetch": cmd_refetch,
            "assign": cmd_assign, "archive": cmd_archive,
            "install": cmd_install, "uninstall": cmd_uninstall}
    if len(argv) < 2 or argv[1] not in cmds:
        print(__doc__)
        return 2
    return cmds[argv[1]](argv[2:])


if __name__ == "__main__":
    sys.exit(main(sys.argv))
