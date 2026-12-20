"""大文件后台下载的测试：本机起一个假 CDN（支持按段取、会随机掐断），走真的下载、解密、改清单、回执。不联网。

运行：python3 -I tests/test_download.py
"""
import base64
import contextlib
import hashlib
import io
import json
import os
import random
import re
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TMP = tempfile.mkdtemp(prefix="wxintake-dl-")
os.environ.update(WXINTAKE_INBOX=os.path.join(TMP, "inbox"), WXINTAKE_STATE=os.path.join(TMP, "state"), WXINTAKE_RECEIPT_QUIET="0",
                  WXINTAKE_PROJECTS=os.path.join(TMP, "Projects"), WXINTAKE_HUB_DB=os.path.join(TMP, "no.db"), WXINTAKE_INLINE_MAX="65536")
PROJ = os.path.join(TMP, "Projects", "20991231某地城中村改造")
os.makedirs(PROJ)
open(os.path.join(PROJ, "AGENTS.md"), "w").write("# 测试\n\n- 微信标签：#青桐湾\n")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin"))
import wxintake as W  # noqa: E402

CDN, LOG, CFG = {}, [], {"cut": 0.0, "gone": False, "range": True, "slow": 0.0}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        b = CDN.get(self.path)
        if b is None or CFG["gone"]:
            return self.send_error(403)
        m = CFG["range"] and re.match(r"bytes=(\d+)-(\d+)", self.headers.get("Range") or "")
        a, z = (int(m[1]), min(int(m[2]), len(b) - 1)) if m else (0, len(b) - 1)
        LOG.append((self.path, a, z))
        self.send_response(206 if m else 200)
        self.send_header("Content-Length", str(z - a + 1))
        if m:
            self.send_header("Content-Range", f"bytes {a}-{z}/{len(b)}")
        self.end_headers()
        if CFG["slow"]:
            time.sleep(CFG["slow"])
        body = b[a:z + 1]
        if random.random() < CFG["cut"]:                  # 说好这么长，传到一半断开
            body = body[:len(body) // 2]
            self.close_connection = True
        with contextlib.suppress(OSError):
            self.wfile.write(body)


srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
ROOT = f"http://127.0.0.1:{srv.server_address[1]}"
real_check = W.check_url
W.check_url = lambda u: None if u.startswith(ROOT) else real_check(u)
W.SEG, W.DISK_RESERVE = 65536, 0
W.kc_set, W.kc_get = (lambda *a, **k: None), (lambda *a, **k: None)
OWNER = "owner@im.wechat"
W.ensure_dir(W.STATE_DIR)
W.save_state({"bot_id": "b@im.bot", "owner_user_id": OWNER, "api_base": W.API_BASE_DEFAULT, "cdn_base": W.CDN_BASE_DEFAULT})
sent, fails, mid = [], [], [1000]


def boot():
    d = W.Daemon()
    d.token, d.send_text = "x", lambda t: sent.append(t) or True
    threading.Thread(target=d.download_loop, daemon=True).start()
    return d


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    ok or fails.append(what)


def until(f, t=20):
    end = time.time() + t
    while time.time() < end:
        if f():
            return True
        time.sleep(0.02)
    return False


def item(plain, name=None, bad_key=False, kind="file", **extra):
    key, p = os.urandom(16), f"/f{len(CDN)}"
    CDN[p] = subprocess.run([W.OPENSSL, "enc", "-aes-128-ecb", "-K", key.hex()], input=plain, capture_output=True, check=True).stdout
    k = os.urandom(16) if bad_key else key
    sub = {"media": {"full_url": ROOT + p, "aes_key": base64.b64encode(k.hex().encode()).decode()}, **extra}
    if kind == "file":
        sub.update(file_name=name, md5=hashlib.md5(plain).hexdigest(), len=str(len(plain)))
    return {"type": {"file": 4, "video": 5}[kind], f"{kind}_item": sub}, p


def msg(*items):
    mid[0] += 1
    return {"message_id": mid[0], "from_user_id": OWNER, "message_type": 1, "context_token": "C", "item_list": list(items)}


text = lambda t: {"type": 1, "text_item": {"text": t}}      # noqa: E731
man = lambda d_: json.load(open(os.path.join(W.INBOX, d_, "manifest.json")))      # noqa: E731
find = lambda d_, n: next((i for i in man(d_)["items"] if i.get("original_name") == n), {})      # noqa: E731
same = lambda d_, i, b: open(os.path.join(W.INBOX, d_, i["file"]), "rb").read() == b      # noqa: E731
random.seed(7)

# 1 当场下的小文件：传到一半断了，从断的地方接着，不从头来
small = os.urandom(50000)
it, p = item(small, "小.zip")
CFG["cut"] = 1.0
got = {}
t = threading.Thread(target=lambda: got.update(b=W.fetch_bytes(ROOT + p)))
t.start()
until(lambda: len(LOG) >= 1)
CFG["cut"] = 0.0
t.join(20)
check(got.get("b") == CDN[p] and LOG[-1][1] > 0, "小文件断了接着下")
big = os.urandom(65536 * 40 + 123)
it, p = item(big, "大 图纸.zip")
try:
    W.fetch_bytes(ROOT + p)
    check(False, "超过大小要转后台")
except W.TooBig as e:
    check(e.args[0] == len(CDN[p]), "超过大小要转后台")

# 2 大文件：回执马上发，下载期间照常收消息；随机掐断也完整
d = boot()
CFG.update(cut=0.3, slow=0.05)
d.handle(msg(text("#青桐湾 第一批")))
bdir = d.st["current_batch"]["dir"]
t0 = time.time()
d.handle(msg(it))
d._flush_locked()
check(time.time() - t0 < 1 and "1 个大文件" in sent[-1] and "后台下载" in sent[-1], "大文件不占主流程，回执说明正在下载")
check(find(bdir, "大 图纸.zip").get("status") == "downloading", "清单里标 downloading")
until(lambda: d.dl and d.dl.got() > 0)
t0 = time.time()
d.handle(msg(text("下载期间的一条文字，层高改三点六")))
check(time.time() - t0 < 0.5 and any(i.get("kind") == "text" for i in man(bdir)["items"]), "下载期间照常收消息")
check("正在下载 1 个大文件" in d.status_line() and json.load(open(W.STATUS_FILE))["downloads"]["n"] == 1, "#状态 和公开状态里有进度")
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    W.cmd_pull(["--project", PROJ])
rep = json.loads(buf.getvalue())["batches"][0]
check(rep.get("still_downloading", [{}])[0].get("name") == "大 图纸.zip", "pull 报告还在下载的")
with contextlib.redirect_stderr(io.StringIO()):
    check(W.cmd_done([rep["batch_id"]]) == 1, "还在下载时不给标记已处理")
check(until(lambda: find(bdir, "大 图纸.zip").get("status") == "ok", 60), "下完了")
i = find(bdir, "大 图纸.zip")
check(same(bdir, i, big) and i["md5_match"] and i["len_match"] and i["file"] == "大 图纸.zip", "内容、md5、长度、文件名都对")
check(until(lambda: "下载完成" in sent[-1]) and "大 图纸.zip" in sent[-1] and "#青桐湾 第一批" in sent[-1], "下完发微信")
check(len([x for x in man(bdir)["items"] if x.get("original_name")]) == 1 and [x["seq"] for x in man(bdir)["items"]] == sorted(x["seq"] for x in man(bdir)["items"]), "清单里只有一条、顺序没变")
check(not os.listdir(W.DOWNLOAD_DIR) and not any(".part" in f for f in os.listdir(os.path.join(W.INBOX, bdir))), "没有残留")
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    W.cmd_pull(["--project", PROJ])
check("大 图纸.zip" in json.loads(buf.getvalue())["batches"][0]["copied"], "下完再 pull 就有了")

# 3 下到一半传送门重启：只补缺的段
CFG.update(cut=0.0, slow=0.1)
big2 = os.urandom(65536 * 60)
it, p = item(big2, "重启.zip")
LOG.clear()
d.handle(msg(it))
check(until(lambda: d.dl and len(d.dl.done) >= 12), "先下了一部分")
d.stop.set()
d.dl_wake.set()
done = len(json.load(open(os.path.join(W.DOWNLOAD_DIR, os.listdir(W.DOWNLOAD_DIR)[0], "got.json")))["done"])
time.sleep(0.4)
d.persist()
LOG.clear()
d = boot()
check(until(lambda: find(bdir, "重启.zip").get("status") == "ok", 40) and same(bdir, find(bdir, "重启.zip"), big2), "重启后接着下完，内容对")
n = len([x for x in LOG if x[2] - x[1] > 100])
check(0 < n <= 61 - done, f"只补缺的段（已有 {done}，重启后取了 {n}，共 61）")

# 4 链接过期：说清楚；refetch 之后能补回来
CFG.update(slow=0.0, gone=True)
it, p = item(big, "过期.zip")
d.handle(msg(text("#青桐湾 第二批")))
b2 = d.st["current_batch"]
d.handle(msg(it))
check(until(lambda: find(b2["dir"], "过期.zip").get("status") == "failed") and until(lambda: "没下成" in sent[-1]) and "重新发" in sent[-1], "链接过期时说清楚要重发")
CFG["gone"] = False
d.handle(msg(text("#结束")))
bid = man(b2["dir"])["batch_id"]
with contextlib.redirect_stdout(io.StringIO()):
    check(W.cmd_refetch([bid]) == 0, "refetch 排进下载")
d.dl_wake.set()
check(until(lambda: find(b2["dir"], "过期.zip").get("status") == "ok") and same(b2["dir"], find(b2["dir"], "过期.zip"), big)
      and man(b2["dir"])["status"] == "sealed" and "error" not in find(b2["dir"], "过期.zip"), "补下成功，批次仍是已封")

# 5 密钥不对；同一批里重复；标签和文件在同一条消息里；没有声明大小的视频；服务端不支持按段取
d.handle(msg(text("#青桐湾 第三批")))
b3 = d.st["current_batch"]["dir"]
d.handle(msg(item(b"AC1032" + big, "线性图.dwg", bad_key=True)[0]))
check(until(lambda: find(b3, "线性图.dwg").get("reason") == "key_mismatch") and until(lambda: "压缩成 zip" in sent[-1]), "密钥不对：提示压缩成 zip")
d.handle(msg(item(big, "甲.zip")[0]))
d.handle(msg(item(big, "乙.zip")[0]))
check(until(lambda: find(b3, "乙.zip").get("status") == "duplicate") and "没有另存" in (until(lambda: "没有另存" in sent[-1]) and sent[-1] or ""), "同一批里重复的不另存")
d.handle(msg(text("#青桐湾 第四批"), item(big2, "同条.zip")[0]))
b4 = d.st["current_batch"]["dir"]
check(until(lambda: find(b4, "同条.zip").get("status") == "ok") and same(b4, find(b4, "同条.zip"), big2), "标签和文件同一条消息：取的是对的那条")
d.handle(msg(item(big, kind="video")[0]))
check(until(lambda: any(x["kind"] == "video" and x["status"] == "ok" for x in man(b4)["items"])), "没声明大小的视频也转后台下完")
CFG["range"] = False
d.handle(msg(item(small, "不分段.zip")[0]))
check(find(b4, "不分段.zip").get("status") == "ok", "服务端不支持按段取：小文件照常")
d.handle(msg(item(big, "不分段的大文件.zip")[0]))
check(until(lambda: "不支持分段" in find(b4, "不分段的大文件.zip").get("error", "")), "服务端不支持按段取：大文件直说，不闷头重试")
CFG["range"] = True

# 6 硬盘不够：不下，说清楚
W.DISK_RESERVE = 1 << 60
d.handle(msg(item(big, "太大.zip")[0]))
check(until(lambda: "硬盘不够" in find(b4, "太大.zip").get("error", "")) and until(lambda: "硬盘不够" in sent[-1]), "硬盘不够时不下")
check(W.human(493492032) == "470.6MB" and W.human(5) == "1KB", "大小写法")

d.stop.set()
print("\n全部通过" if not fails else f"\n{len(fails)} 项失败：{fails}", " (测试目录", TMP + ")")
sys.exit(1 if fails else 0)
