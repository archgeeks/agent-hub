"""离线测试：不联网，模拟 iLink 下发的消息，验证落盘、manifest、去重、回执。

运行：python3 -I tests/test_offline.py
"""
import base64
import hashlib
import json
import os
import subprocess
import sys
import tempfile

TMP = tempfile.mkdtemp(prefix="wxintake-test-")
os.environ["WXINTAKE_INBOX"] = os.path.join(TMP, "inbox")
os.environ["WXINTAKE_STATE"] = os.path.join(TMP, "state")
os.environ["WXINTAKE_RECEIPT_QUIET"] = "0"
os.environ["WXINTAKE_PROJECTS"] = os.path.join(TMP, "Projects")
os.environ["WXINTAKE_HUB_DB"] = os.path.join(TMP, "no-hub.db")
PROJ = os.path.join(TMP, "Projects", "20991231某地城中村改造")
os.makedirs(PROJ)
open(os.path.join(PROJ, "AGENTS.md"), "w").write("# 测试项目\n\n- 微信标签：#青桐湾 #云溪\n")
OTHER = os.path.join(TMP, "Projects", "20991230另一个项目")
os.makedirs(OTHER)
open(os.path.join(OTHER, "AGENTS.md"), "w").write("# 另一个\n微信标签：#柳岸\n")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin"))
import wxintake as W  # noqa: E402

OWNER = "owner@im.wechat"
W.ensure_dir(W.STATE_DIR)
W.save_state({"bot_id": "testbot@im.bot", "owner_user_id": OWNER,
              "api_base": W.API_BASE_DEFAULT, "cdn_base": W.CDN_BASE_DEFAULT})

CDN = {}  # url -> ciphertext


def enc(plain: bytes, key: bytes) -> bytes:
    p = os.path.join(TMP, "p.bin")
    c = os.path.join(TMP, "c.bin")
    open(p, "wb").write(plain)
    subprocess.run([W.OPENSSL, "enc", "-aes-128-ecb", "-K", key.hex(), "-in", p, "-out", c],
                   check=True)
    return open(c, "rb").read()


def fake_fetch(url):
    W.check_url(url)
    if url not in CDN:
        raise RuntimeError("404")
    return CDN[url]


W.fetch_bytes = fake_fetch
W.kc_set = lambda *a, **k: None   # 测试不碰真钥匙串
W.kc_get = lambda *a, **k: None
CLIP = []
W.set_clipboard = lambda t: CLIP.append(t) or True
sent = []
d = W.Daemon()
d.token = "x"
d.send_text = lambda t: sent.append(t) or True

mid_counter = [1000]


def msg(items, frm=OWNER, mid=None):
    mid_counter[0] += 1
    return {"message_id": mid or mid_counter[0], "from_user_id": frm, "message_type": 1,
            "context_token": "CTX-SECRET", "item_list": items}


def text(t):
    return {"type": 1, "text_item": {"text": t}}


def media_item(kind, plain, key_mode, extra=None):
    key = os.urandom(16)
    url = f"https://novac2c.cdn.weixin.qq.com/c2c/download?encrypted_query_param={kind}{len(CDN)}"
    CDN[url] = enc(plain, key)
    media = {"full_url": url}
    sub = dict(extra or {})
    if key_mode == "hex_field":
        sub["aeskey"] = key.hex()
    elif key_mode == "b64raw":
        media["aes_key"] = base64.b64encode(key).decode()
    else:  # b64hex
        media["aes_key"] = base64.b64encode(key.hex().encode()).decode()
    sub["media"] = media
    t = {"image": 2, "voice": 3, "file": 4, "video": 5}[kind]
    return {"type": t, f"{kind}_item": sub}


fails = []


def check(cond, what):
    print(("PASS " if cond else "FAIL ") + what)
    if not cond:
        fails.append(what)


jpg = b"\xff\xd8\xff\xe0" + os.urandom(5000)
pdf = b"%PDF-1.7\n" + os.urandom(300000)

# 1 标签开批
d.handle(msg([text("#青桐湾 王工反馈")]))
check(sent and "已开批" in sent[-1], "标签开批回执")
cur = d.st["current_batch"]
bdir = os.path.join(W.INBOX, cur["dir"])
check("青桐湾 王工反馈" in cur["dir"], "批次目录名含标签")

# 2 混合内容
d.handle(msg([text("王工：立面要再收一收，下周三前给两版")]))
d.handle(msg([media_item("image", jpg, "hex_field")]))
d.handle(msg([media_item("file", pdf, "b64hex",
                         {"file_name": "青桐湾 地形图.pdf",
                          "md5": hashlib.md5(pdf).hexdigest(), "len": str(len(pdf))})]))
d.handle(msg([media_item("voice", b"#!SILK_V3" + os.urandom(800), "b64hex",
                         {"encode_type": 6, "playtime": 3200, "text": "三点要求"})]))
d.handle(msg([{"type": 9, "weird": True}]))
d.handle(msg([{"type": 4, "file_item": {"file_name": "坏.dwg",
               "media": {"full_url": "https://novac2c.cdn.weixin.qq.com/c2c/missing",
                         "aes_key": base64.b64encode(os.urandom(16)).decode()}}}]))
# 重复文件（同内容，不同消息）
d.handle(msg([media_item("file", pdf, "b64raw", {"file_name": "青桐湾 地形图.pdf"})]))
# 重复投递（同 message_id）
dup_mid = mid_counter[0]
d.handle(msg([text("不应出现")], mid=dup_mid))
d._flush_locked()
receipt = sent[-1]
print("  回执：", receipt.replace("\n", " / "))
check("已收 6 条" in receipt and "累计 6 条" in receipt and "1 条重复" in receipt and "不支持类型" in receipt
      and "下载失败" in receipt, "回执如实（6 条有效、1 重复、1 不支持、1 失败）")

man = json.load(open(os.path.join(bdir, "manifest.json")))
items = [i for i in man["items"] if i["kind"] != "label"]
check(len(items) == 7, f"manifest 条目数 7（含重复记录），实际 {len(items)}")
ok_files = [i for i in items if i["status"] == "ok"]
all_ok = True
for i in ok_files:
    p = os.path.join(bdir, i["file"])
    if not os.path.exists(p) or hashlib.sha256(open(p, "rb").read()).hexdigest() != i["sha256"]:
        all_ok = False
check(all_ok and len(ok_files) == 4, "4 个成功条目（文字/图/文件/语音）文件存在且哈希一致")
img = next(i for i in items if i["kind"] == "image")
check(img["file"].endswith(".jpg") and open(os.path.join(bdir, img["file"]), "rb").read() == jpg,
      "图片解密正确并识别为 jpg")
f = next(i for i in items if i["kind"] == "file" and i["status"] == "ok")
check(f["file"] == "青桐湾 地形图.pdf" and f["md5_match"] and f["len_match"],
      "文件保持原名、md5 与长度校验通过")
v = next(i for i in items if i["kind"] == "voice")
check(v.get("voice_text_by_wechat") == "三点要求" and v["file"].endswith(".silk"),
      "语音存原件并记录微信转文字")
check(any(i["status"] == "duplicate" and i["duplicate_of"] == f["seq"] for i in items),
      "重复文件标记 duplicate_of，未另存文件")
check(len([n for n in os.listdir(bdir) if n.endswith(".pdf")]) == 1, "目录里只有一份 pdf")
raws = os.listdir(os.path.join(bdir, "raw"))
check(len(raws) == 7 and all("CTX-SECRET" not in open(os.path.join(bdir, "raw", r)).read()
                              for r in raws), "每条消息有原始数据备份且不含 context_token")
check(not any(n.endswith(".part") for n in os.listdir(bdir)), "无半截临时文件残留")

# 2b 密钥对不上（实测 dwg）：回执提示压缩成 zip 再发
bad = media_item("file", b"AC1032" + os.urandom(5000), "b64hex", {"file_name": "线性图.dwg"})
bad["file_item"]["media"]["aes_key"] = base64.b64encode(os.urandom(16).hex().encode()).decode()
d.handle(msg([bad]))
d._flush_locked()
check("压缩成 zip" in sent[-1], "密钥对不上时回执提示压缩成 zip 再发")

# 3 封批
d.handle(msg([text("#结束")]))
check("已封批" in sent[-1], "#结束 封批回执")
man = json.load(open(os.path.join(bdir, "manifest.json")))
check(man["status"] == "sealed" and man["sealed_reason"] == "end_cmd", "manifest 状态 sealed")

# 4 无标签 → 未归类
d.handle(msg([text("随手一条")]))
d._flush_locked()
check("未归类" in sent[-1] and "未归类" in d.st["current_batch"]["dir"], "无标签进未归类")

# 5 陌生人
before = len(sent)
d.handle(msg([text("hi")], frm="stranger@im.wechat"))
check(len(sent) == before and os.listdir(os.path.join(W.STATE_DIR, "rejected")),
      "陌生人消息存档到 rejected/，不回复、不进收件箱")

# 6 标签消息里带正文
d.handle(msg([text("#柳岸 现场\n甲方说红线退 3 米")]))
d._flush_locked()
cur = d.st["current_batch"]
m2 = json.load(open(os.path.join(W.INBOX, cur["dir"], "manifest.json")))
check(any(i["kind"] == "text" for i in m2["items"]), "标签同条正文作为文字条目入批")

# 7 索引
idx = json.load(open(os.path.join(W.INBOX, "index.json")))
check(len(idx["batches"]) == 3 and all(not b["processed"] for b in idx["batches"]),
      "index.json 记录 3 个批次，均未处理")

# 8 状态文件不含凭据
st_txt = open(W.STATE_FILE).read()
check("CTX-SECRET" not in st_txt and '"x"' not in st_txt, "state.json 不含凭据")

# 9 白名单
try:
    W.check_url("https://evil.example.com/a")
    check(False, "外连白名单拒绝非微信域名")
except W.HostRefused:
    check(True, "外连白名单拒绝非微信域名")

# 9b 唤醒：一两个字不入库
before_dirs = set(os.listdir(W.INBOX)); before_sent = len(sent)
d.handle(msg([text("在")]))
check(len(sent) == before_sent + 1 and "窗口" in sent[-1] and set(os.listdir(W.INBOX)) == before_dirs,
      "一两个字的消息算唤醒：回复窗口状态、不新建批次")
cur_man = json.load(open(os.path.join(W.INBOX, d.st["current_batch"]["dir"], "manifest.json")))
check(not any(i.get("kind") == "text" and i.get("chars") == 1 for i in cur_man["items"]), "唤醒字不出现在批次里")
yes = ["收到", "收到。", "好的收到", "收到收到", "OK", "ok!", "ＯＫ", "Okay~", "okkk", "👌", "👌🏻👌🏻👌🏻", "👍❤️🙏", "👨‍👩‍👧‍👦",
       "[强]", "[OK][OK]", "/:strong", "好的👌", "嗯嗯嗯", "哈哈哈哈", "辛苦了！", "续一下", "知道了", "。。。"]
no = ["收到，层高改 3.6", "好的，用方案二", "没收到", "不可以", "地下车库", "138", "#收到", "https://ok.com", "[3.6]", "ok 明天发图"]
check([t for t in yes if not W.is_wake(t)] == [], "收到 / ok / 表情一类都算续窗口")
check([t for t in no if W.is_wake(t)] == [], "夹着别的内容、数字、标签的不算")
before_sent = len(sent)
d.handle(msg([text("👌🏻👌🏻👌🏻")]))
check(len(sent) == before_sent + 1 and "窗口" in sent[-1] and set(os.listdir(W.INBOX)) == before_dirs, "连发表情：只续窗口，不新建批次")
d.handle(msg([text("层高改三")]))
cur_man = json.load(open(os.path.join(W.INBOX, d.st["current_batch"]["dir"], "manifest.json")))
check(any(i.get("chars") == 4 for i in cur_man["items"]), "四个字的正常文字仍入库")

# 9c 项目对应与回执
PROJ = os.path.realpath(PROJ); OTHER = os.path.realpath(OTHER)
check(W.match_project("青桐湾 王工反馈")["root"] == PROJ, "标签精确对应项目")
check(W.match_project("青桐湾城中村")["match"] == "fuzzy", "标签模糊对应项目")
check(W.match_project("随便")["match"] == "none", "对不上的标签返回未匹配")
first_dir = [b for b in json.load(open(os.path.join(W.INBOX, "index.json")))["batches"]
             if b["label"] == "青桐湾 王工反馈"][0]["dir"]
fm = json.load(open(os.path.join(W.INBOX, first_dir, "manifest.json")))
check(fm["project"].get("root") == PROJ, "开批时 manifest 记下对应项目")
d.handle(msg([text("#青桐湾 第二批")]))
check("项目：20991231某地城中村改造" in sent[-1], "开批回执写明项目名")

# 9d #贴
d.handle(msg([text("#贴 甲方邮箱 someone@example.com")]))
check(CLIP and CLIP[-1] == "甲方邮箱 someone@example.com" and "剪贴板" in sent[-1],
      "#贴 文字进 Mac 剪贴板并回执")

# 9e pull / done
os.chdir(PROJ)
import io, contextlib
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc = W.cmd_pull([])
rep = json.loads(buf.getvalue())
b0 = [b for b in rep["batches"] if b["label"] == "青桐湾 王工反馈"][0]
dst = b0["dest"]
check(rc == 0 and os.path.isfile(os.path.join(dst, "青桐湾 地形图.pdf")) and len(b0["copied"]) == 4,
      "pull 把本项目批次的 4 个成功原件复制进 input/wechat/")
check(any(f["kind"] == "unsupported" for f in b0["failed_or_unsupported"]), "pull 报告不支持与失败条目")
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    W.cmd_pull([])
b1 = [b for b in json.loads(buf.getvalue())["batches"] if b["label"] == "青桐湾 王工反馈"][0]
check(not b1["copied"] and len(b1["already_there"]) == 4, "重复 pull 幂等，不产生重复文件")
open(os.path.join(dst, "青桐湾 地形图.pdf"), "ab").write(b"x")
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc = W.cmd_pull([])
b2 = [b for b in json.loads(buf.getvalue())["batches"] if b["label"] == "青桐湾 王工反馈"][0]
check(rc == 1 and b2["conflicts"] == ["青桐湾 地形图.pdf"], "目标同名不同内容：不覆盖、报冲突")
with contextlib.redirect_stdout(io.StringIO()):
    W.cmd_done([b0["batch_id"]])
row = [b for b in json.load(open(os.path.join(W.INBOX, "index.json")))["batches"]
       if b["batch_id"] == b0["batch_id"]][0]
check(row["processed"] and row["copied_to"] == dst, "done 标记已处理，索引保留复制去向")
d.inbox.save_man(d.inbox.load_man(row["dir"]))
row = [b for b in json.load(open(os.path.join(W.INBOX, "index.json")))["batches"]
       if b["batch_id"] == b0["batch_id"]][0]
check(row["processed"] and row.get("copied_to"), "守护进程再写索引不会冲掉已处理标记")
unsorted = [b for b in json.load(open(os.path.join(W.INBOX, "index.json")))["batches"]
            if b["label"] is None][0]
with contextlib.redirect_stdout(io.StringIO()):
    W.cmd_pull(["--batch", unsorted["batch_id"], "--project", OTHER])
check(os.path.exists(os.path.join(OTHER, "input", "wechat", unsorted["dir"]))
      and json.load(open(os.path.join(W.INBOX, unsorted["dir"], "manifest.json")))["project"]["match"] == "manual",
      "已封批的未归类批次可用 --batch 手动归入指定项目")
cur_dir = d.st["current_batch"]["dir"]
cur_id = d.inbox.load_man(cur_dir)["batch_id"]
with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
    W.cmd_pull(["--batch", cur_id, "--project", OTHER])
check(not os.path.exists(os.path.join(OTHER, "input", "wechat", cur_dir)),
      "仍在接收中的批次不能手动改归属")

# 9g 分拣：未归类只报数量、忽略、手动归入、超期不报、归档
d.inbox.end_current()
d.handle(msg([text("未归类的一条")]))
d.inbox.end_current(); d.persist()
idx = json.load(open(os.path.join(W.INBOX, "index.json")))
loose = [b for b in idx["batches"] if b["label"] is None and not b.get("project_root") and b["status"] == "sealed"]
lid = loose[-1]["batch_id"] if loose else None
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    W.cmd_pull([])
rep = json.loads(buf.getvalue())
check(lid and rep["unmatched_count"] >= 1 and "unmatched" not in rep and "不要主动追问" in rep.get("note", ""),
      "pull 默认只报未归类数量，不列明细，并提示不要主动追问")
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    W.cmd_pull(["--unmatched"])
check(any(u["batch_id"] == lid for u in json.loads(buf.getvalue())["unmatched"]), "--unmatched 才列明细")
with contextlib.redirect_stdout(io.StringIO()):
    W.cmd_skip([lid])
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    W.cmd_pull(["--unmatched"])
check(all(u["batch_id"] != lid for u in json.loads(buf.getvalue()).get("unmatched", [])), "忽略后不再出现")
d.inbox.save_man(d.inbox.load_man([b for b in json.load(open(os.path.join(W.INBOX, "index.json")))["batches"] if b["batch_id"] == lid][0]["dir"]))
row = [b for b in json.load(open(os.path.join(W.INBOX, "index.json")))["batches"] if b["batch_id"] == lid][0]
check(row.get("ignored"), "守护进程再写索引不会冲掉忽略标记")
# 手动归入
d.inbox.end_current()
d.handle(msg([text("另一条没标签的")]))
d.inbox.end_current(); d.persist()
lid2 = [b for b in json.load(open(os.path.join(W.INBOX, "index.json")))["batches"]
        if b["label"] is None and not b.get("ignored") and not b.get("project_root") and b["status"] == "sealed"][-1]["batch_id"]
with contextlib.redirect_stdout(io.StringIO()):
    rc = W.cmd_assign([lid2, "--project", OTHER])
os.chdir(OTHER)
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    W.cmd_pull([])
check(rc == 0 and any(b["batch_id"] == lid2 for b in json.loads(buf.getvalue())["batches"]),
      "assign 归给某项目后，该项目 pull 能拿到")
os.chdir(PROJ)
# 超期不报
old = dict(W.Inbox({})._index()); 
with W.index_lock():
    ix = W.Inbox({})._index()
    for b in ix["batches"]:
        if b["label"] is None and not b.get("ignored") and not b.get("project_root"):
            b["opened_at"] = "2020-01-01T00:00:00+08:00"
    W.atomic_json(W.batch_index_path(), ix)
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    W.cmd_pull([])
stale_left = json.loads(buf.getvalue())["unmatched_count"]
check(stale_left == 0, f"超过 {W.UNMATCHED_DAYS} 天的未归类不再报（剩 {stale_left}）")
# 归档
with W.index_lock():
    ix = W.Inbox({})._index()
    for b in ix["batches"]:
        if b.get("ignored"):
            b["ignored_at"] = "2020-01-01T00:00:00+08:00"
    W.atomic_json(W.batch_index_path(), ix)
n = W.archive_old()
row = [b for b in json.load(open(os.path.join(W.INBOX, "index.json")))["batches"] if b["batch_id"] == lid][0]
check(n >= 1 and row["archived"] and row["dir"].startswith("_归档/")
      and os.path.isfile(os.path.join(W.INBOX, row["dir"], "manifest.json")),
      "已忽略超 30 天移进 _归档/，索引指向新位置，文件还在")

# 9f 公开状态文件
d.persist()
stj = json.load(open(W.STATUS_FILE))
check(stj["name"] == "AI传送门" and "CTX" not in json.dumps(stj) and "token" not in json.dumps(stj).lower().replace("context", ""),
      "status.json 有状态、无凭据")

# 10 台账
led = [json.loads(l) for l in open(W.LEDGER_FILE)]
check(any(l["dir"] == "in" for l in led) and all("CTX-SECRET" not in json.dumps(l) for l in led),
      "台账记录入件且不含凭据")

# 11 出件：发送单 + 串行发送（上传与发送打桩）
src = os.path.join(TMP, "立面方案 v3.pdf"); open(src, "wb").write(pdf)
img = os.path.join(TMP, "效果图.png"); open(img, "wb").write(b"\x89PNG" + os.urandom(100))
rc = W.cmd_send([src, img, "--note", "立面方案第三版", "--project", "青桐湾", "--agent", "Claude Code"])
jobs = [n for n in os.listdir(W.OUTBOX_DIR) if not n.startswith(".")]
check(rc == 0 and len(jobs) == 1, "send 命令生成一张发送单")
items_sent = []
d.send_item = lambda it: items_sent.append(it) or (True, "")
W.upload_media = lambda api, tok, cdn, to, path, mt, wd: {
    "encrypt_query_param": "P", "aes_key_hex": "00" * 16, "rawsize": os.path.getsize(path),
    "filesize": 16, "md5": "m", "mt": mt}
d.ctx_token, d.st["ctx_at"] = None, 0
check(not d.window_open(), "无回复凭证时窗口关闭（出件排队）")
d.ctx_token, d.st["ctx_at"] = "CTX", __import__("time").time()
d.process_job(os.path.join(W.OUTBOX_DIR, jobs[0]))
kinds = [i["type"] for i in items_sent]
check(kinds == [1, 4, 2] and "来自 Claude Code · 青桐湾" in items_sent[0]["text_item"]["text"],
      f"出件顺序：说明→文件→图片，附来源 {kinds}")
check(items_sent[1]["file_item"]["file_name"] == "立面方案 v3.pdf", "文件按原名发出")
check(not os.listdir(W.OUTBOX_DIR) or all(n.startswith(".") for n in os.listdir(W.OUTBOX_DIR)),
      "发送成功后出件箱清空")
led = [json.loads(l) for l in open(W.LEDGER_FILE)]
check(led[-1]["dir"] == "out" and led[-1]["status"] == "sent", "台账记录出件")

# 12 回复配额：每张凭证约 10 条，用到第 9 条停、第 10 条提示"回个字继续"；续发不重复说明行
for i in range(12):
    open(os.path.join(TMP, f"q{i}.txt"), "w").write(f"q{i}")
rc = W.cmd_send([os.path.join(TMP, f"q{i}.txt") for i in range(12)] + ["--note", "配额测试"])
shipped = []
def fake_send(it):
    if d.quota_left() <= 0:
        return False, "quota"
    d.st["ctx_used"] = d.st.get("ctx_used", 0) + 1
    shipped.append(it)
    return True, ""
d.send_item = fake_send
d.ctx_token, d.st["ctx_at"], d.st["ctx_used"] = "CTX2", __import__("time").time(), 0
jd = [os.path.join(W.OUTBOX_DIR, n) for n in os.listdir(W.OUTBOX_DIR) if not n.startswith(".")][0]
d.process_job(jd)
check(len(shipped) == 9 and d.quota_left() == 1 and os.path.isdir(jd), "配额只剩 1 条时停下，发送单留在出件箱")
jj = json.load(open(os.path.join(jd, "job.json")))
check(jj["progress"]["head"] and len([v for v in jj["progress"]["files"].values() if v == "sent"]) == 8,
      "进度写回发送单：说明行 + 8 个文件已发")
# 模拟出件线程发"还有没发完"的提示
if d.window_open() and d.quota_left() == 1:
    d.send_item({"type": 1, "text_item": {"text": f"还有 {W.outbox_count()} 件没发完"}})
check("没发完" in shipped[-1]["text_item"]["text"] and d.quota_left() == 0, "第 10 条用来提示回个字继续")
d.handle(msg([text("在")]))       # 用户开口：配额清零
before = len(shipped)
d.process_job(jd)
rest = shipped[before:]
check(not os.path.isdir(jd) and all(i["type"] != 1 or "配额测试" not in i["text_item"]["text"] for i in rest)
      and len([i for i in rest if i["type"] in (2, 4)]) == 4, "续发只发剩下 4 个文件，不重复说明行")

# 13 断网不判失败：留在出件箱隔一会儿再传，恢复后发出；对方明确拒绝的照旧 3 次就停
import urllib.error as _ue
real_upload = W.upload_media
def only_job():
    return [os.path.join(W.OUTBOX_DIR, n) for n in os.listdir(W.OUTBOX_DIR) if not n.startswith(".")][0]
def job_of(j):
    return json.load(open(os.path.join(j, "job.json")))
page = os.path.join(TMP, "工具.html"); open(page, "w").write("<p>x</p>")
def net_down(*a, **k):
    raise _ue.URLError("EOF occurred in violation of protocol")
d.st["ctx_used"], d.st["ctx_at"] = 0, __import__("time").time() - 60
W.cmd_send([page, "--note", "断网测试"]); jd = only_job(); shipped.clear()
W.upload_media = net_down
for _ in range(5):
    d.process_job(jd)
jj = job_of(jd)
check(os.path.isdir(jd) and jj["retry"]["n"] == 5 and "工具.html" not in jj["progress"]["files"], "断网 5 轮仍留在出件箱，没判失败")
check(len(shipped) == 1, "断网重试不重复发说明行")
check(W.retry_waiting(jd, d.st["ctx_at"]) and not W.retry_waiting(jd, __import__("time").time() + 1), "没到时间先等着；用户一开口马上再试")
check(W.outbox_retrying() == 1, "状态里能看到有 1 件在等网络")
W.upload_media = real_upload
d.process_job(jd)
check(not os.path.isdir(jd) and shipped[-1]["type"] == 4, "网络恢复后自动发出")
W.cmd_send([page]); jd = only_job(); W.upload_media = net_down
for _ in range(W.RETRY_ROUNDS):
    d.process_job(jd)
check(not os.path.isdir(jd) and "网络一直不通" in shipped[-1]["text_item"]["text"], "试满轮数才放弃，并说明原因")
def refuse(*a, **k):
    raise RuntimeError("CDN 拒绝上传 403")
W.cmd_send([page]); jd = only_job(); W.upload_media = refuse
for _ in range(3):
    d.process_job(jd)
check(not os.path.isdir(jd), "对方拒绝的 3 次就停，不一直试")
W.upload_media = real_upload
W.cmd_send(["--text", "一段话"]); jd = only_job(); d.send_item = lambda it: (False, "net")
d.process_job(jd)
check(os.path.isdir(jd) and not job_of(jd)["progress"]["text"], "断网时文字也不丢（原来会当成已发出）")
d.send_item = fake_send
d.process_job(jd)
check(not os.path.isdir(jd) and shipped[-1]["text_item"]["text"] == "一段话", "恢复后文字补发")

print(f"\n{'全部通过' if not fails else f'{len(fails)} 项失败'}  (测试目录 {TMP})")
sys.exit(1 if fails else 0)
