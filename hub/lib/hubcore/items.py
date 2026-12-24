"""成果协作台：成果登记、发现、状态、反馈。

真相都在项目文件夹的 .hub/ 里：
  .hub/items/<编号>.json      成果（agent 用 hub add 登记的；或自动发现后用户改过状态的）
  .hub/feedback/<编号>.jsonl  批注与回复（只追加）
  .hub/watch.json             本项目补充的发现规则 {"include": [...], "exclude": [...]}
索引库里的 items 表只是缓存，每次扫描重建。
"""
import datetime
import hashlib
import json
import os
import re
import time
import uuid
from pathlib import Path

from . import config
from . import projects as hp

DEFAULT_INCLUDE = ["deliverables/**", "outputs/**", "output/**", "成果/**", "**/审阅/**/index.html"]
# 随手问（不是项目）：当天子文件夹和根目录下能直接看的文件都算产出（2026-12-03 用户要：随手问生成的图要在中台看得到）
QUICK_INCLUDE = ["20??-??-??/**", "*"]
QUICK_EXCLUDE = ["AGENTS.md", "README.md", "CLAUDE.md"]
QUICK_SOURCE = "随手问"
EXCLUDE_DIRS = {"node_modules", ".git", ".hub", "__pycache__", "_dev", "baseline", ".venv", "venv", ".cache", "tmp"}
MAX_WALK = 30_000
MAX_MATCH = 3_000

KINDS = {
    "image": {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"},
    "pdf": {".pdf"},
    "html": {".html", ".htm"},
    "doc": {".md", ".txt"},
    "table": {".csv"},
    "video": {".mp4", ".mov", ".webm"},
    "audio": {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"},
    "file":{".xlsx", ".xls", ".docx", ".pptx", ".dxf", ".dwg", ".ifc", ".glb", ".gltf", ".3dm", ".skp", ".zip"},
}
EXT_KIND = {e: k for k, es in KINDS.items() for e in es}
AUTO = "自动发现"
STATUS = {"approved": "已通过", "changes": "需修改", "rejected": "否决"}


def now():
    return hp.now_iso()


def kind_of(path):
    return EXT_KIND.get(os.path.splitext(path)[1].lower())


def _glob_re(pat):
    out, i = "", 0
    while i < len(pat):
        if pat.startswith("**/", i):
            out += "(?:.*/)?"
            i += 3
        elif pat.startswith("**", i):
            out += ".*"
            i += 2
        elif pat[i] == "*":
            out += "[^/]*"
            i += 1
        elif pat[i] == "?":
            out += "[^/]"
            i += 1
        else:
            out += re.escape(pat[i])
            i += 1
    return re.compile(out + "$")


def hub_dir(root):
    return Path(root) / ".hub"


def watch_rules(root, quick=False):
    try:
        w = json.loads((hub_dir(root) / "watch.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        w = {}
    inc = (QUICK_INCLUDE if quick else DEFAULT_INCLUDE) + list(w.get("include", []))
    exc = (QUICK_EXCLUDE if quick else []) + list(w.get("exclude", []))
    return [_glob_re(p) for p in inc], [_glob_re(p) for p in exc]


def discover(root, quick=False):
    """按规则找成果文件，同一文件夹里的多张图合成一个图集。
    随手问（quick）：每个文件单独一条（同一天的图多半不相干），算作随手问的产出（进「最近交付」）。"""
    inc, exc = watch_rules(root, quick)
    found, walked = [], 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in EXCLUDE_DIRS and not d.startswith("."))
        for fn in filenames:
            walked += 1
            if walked > MAX_WALK or len(found) >= MAX_MATCH:
                break
            rel = os.path.relpath(os.path.join(dirpath, fn), root).replace(os.sep, "/")
            if fn.startswith(".") or not kind_of(fn):
                continue
            if any(r.match(rel) for r in inc) and not any(r.match(rel) for r in exc):
                found.append(rel)
        if walked > MAX_WALK or len(found) >= MAX_MATCH:
            break
    by_dir = {}
    for rel in found:
        by_dir.setdefault(os.path.dirname(rel), []).append(rel)
    items = []
    for d, rels in sorted(by_dir.items()):
        imgs = sorted(r for r in rels if kind_of(r) == "image")
        html_dirs = [r for r in rels if r.endswith("/index.html") or r == "index.html"]
        if len(imgs) >= 2 and not html_dirs and not quick:
            items.append({"kind": "gallery", "path": d or ".", "files": imgs})
            rels = [r for r in rels if r not in imgs]
        for r in sorted(rels):
            items.append({"kind": kind_of(r), "path": r, "files": [r]})
    for it in items:
        it["id"] = "w" + hashlib.sha1(it["path"].encode("utf-8")).hexdigest()[:10]
        it["source"] = AUTO
        p = it["path"]
        if it["kind"] == "html" and p.endswith("/index.html"):
            it["title"] = p[:-len("/index.html")]
        else:
            # 单个文件用文件名当标题（整条路径在卡片上只看得到开头），所在文件夹另给
            it["title"] = p if it["kind"] == "gallery" else os.path.splitext(os.path.basename(p))[0]
            if it["kind"] != "gallery":
                it["dir"] = os.path.dirname(p)
        parts = p.split("/")
        it["stage"] = parts[1] if parts[0] in ("deliverables", "outputs", "output", "成果") and len(parts) > 2 else parts[0]
        mt = 0
        for f in it["files"][:200]:
            try:
                mt = max(mt, os.path.getmtime(os.path.join(root, f)))
            except OSError:
                pass
        it["updated"] = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(mt)) if mt else None
        it["status"] = None
        if quick:
            it["source"], it["created"] = QUICK_SOURCE, it["updated"]
            if it["kind"] != "gallery":
                it["title"] = os.path.splitext(os.path.basename(p))[0]
    return items


# ---------- 登记的成果 ----------

def read_items(root):
    out = {}
    d = hub_dir(root) / "items"
    if d.is_dir():
        for f in d.glob("*.json"):
            try:
                it = json.loads(f.read_text(encoding="utf-8"))
                out[it["id"]] = it
            except (OSError, ValueError, KeyError):
                pass
    return out


def write_item(root, it):
    d = hub_dir(root) / "items"
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / (it["id"] + ".tmp")
    tmp.write_text(json.dumps(it, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(d / (it["id"] + ".json"))


def new_id():
    return "a" + time.strftime("%y%m%d") + uuid.uuid4().hex[:6]


MAX_FOLDER = 500


def folder_files(root, d):
    """文件夹成果里的文件（递归，跳过隐藏和依赖目录），按路径排序，最多 MAX_FOLDER 个。返回 (列表, 总数)。"""
    out, total = [], 0
    for dirpath, dirnames, filenames in os.walk(os.path.join(root, d)):
        dirnames[:] = sorted(x for x in dirnames if x not in EXCLUDE_DIRS and not x.startswith("."))
        for fn in sorted(filenames):
            if fn.startswith("."):
                continue
            total += 1
            if len(out) < MAX_FOLDER:
                full = os.path.join(dirpath, fn)
                try:
                    st = os.stat(full)
                except OSError:
                    continue
                out.append({"rel": os.path.relpath(full, root).replace(os.sep, "/"), "kind": kind_of(fn),
                            "size": st.st_size, "mtime": st.st_mtime})
    return out, total


def _normalize(root, reg):
    """旧版把混合内容的文件夹登记成 file：按文件夹认（只改内存里的，不改登记文件）。"""
    if reg.get("kind") == "file" and reg.get("path") and os.path.isdir(os.path.join(root, reg["path"])):
        reg["kind"], reg["files"] = "folder", [reg["path"]]
    return reg


def _same_target(a, b):
    """两条登记是不是同一个成果：类型、路径相同；多张图拼的图集还要求图一样。"""
    if a.get("kind") != b.get("kind") or a.get("path") != b.get("path"):
        return False
    if a.get("kind") == "gallery" and kind_of(a.get("path") or ""):      # 多张图拼的（path 是第一张图）
        return sorted(a.get("files") or []) == sorted(b.get("files") or [])
    return True


def add_item(root, paths, title=None, kind=None, stage=None, note=None, source=None, session=None):
    rels = []
    for p in paths:
        ap = os.path.abspath(p)
        if not (ap + "/").startswith(str(root).rstrip("/") + "/"):
            raise ValueError(f"不在项目里：{p}")
        if not os.path.exists(ap):
            raise ValueError(f"找不到：{p}")
        rels.append(os.path.relpath(ap, root).replace(os.sep, "/"))
    if not rels:
        raise ValueError("没有文件")
    is_dir = len(rels) == 1 and os.path.isdir(os.path.join(root, rels[0]))
    if is_dir and rels[0] == ".":
        raise ValueError("不能把整个项目登记成一个成果，请指定里面的文件夹或文件")
    if not kind:
        if is_dir:
            d = rels[0]
            fs, _ = folder_files(root, d)
            imgs = [f["rel"] for f in fs if f["kind"] == "image"]
            if os.path.exists(os.path.join(root, d, "index.html")):
                kind, rels = "html", [f"{d}/index.html"]
            elif imgs and len(imgs) == len(fs):              # 全是图才当图集；混合的当文件夹
                kind, rels = "gallery", imgs
            else:
                kind = "folder"
        elif len(rels) > 1 and all(kind_of(r) == "image" for r in rels):
            kind = "gallery"
        else:
            kind = kind_of(rels[0]) or "file"
    path = rels[0] if kind != "gallery" or len(paths) > 1 else os.path.relpath(os.path.abspath(paths[0]), root)
    default_title = os.path.basename(path) if is_dir else os.path.splitext(os.path.basename(rels[0]))[0]
    it = {"id": new_id(), "kind": kind, "title": title or default_title, "path": path,
          "files": rels, "stage": stage, "note": note, "status": None, "source": source or "agent",
          "session": session, "created": now(), "updated": now()}
    # 同一个成果再次交付：更新原来那条，不新建；更早的重复登记（没批注、没标记）顺手删掉
    olds = sorted((o for o in read_items(root).values() if _same_target(_normalize(root, o), it)),
                  key=lambda o: o.get("created") or "", reverse=True)
    if olds:
        old = olds[0]
        it = {**old, **{k: v for k, v in it.items() if k != "id" and (v is not None or k in ("status",))},
              "note": note if note is not None else old.get("note"),
              "stage": stage if stage is not None else old.get("stage"),
              "title": title or old.get("title") or default_title,
              "first_created": old.get("first_created") or old.get("created"),
              "deliveries": (old.get("deliveries") or 1) + 1}
        append_feedback(root, it["id"], {"type": "redeliver", "by": it["source"], "prev_status": old.get("status")})
        for dup in olds[1:]:
            if not dup.get("status") and not fb_path(root, dup["id"]).exists():
                try:
                    (hub_dir(root) / "items" / (dup["id"] + ".json")).unlink()
                except OSError:
                    pass
    write_item(root, it)
    it["redelivered"] = bool(olds)
    return it


# ---------- 反馈 ----------

def fb_path(root, iid):
    return hub_dir(root) / "feedback" / f"{iid}.jsonl"


def read_feedback(root, iid):
    out = []
    try:
        with open(fb_path(root, iid), encoding="utf-8") as f:
            for line in f:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        pass
    return out


def append_feedback(root, iid, ev):
    p = fb_path(root, iid)
    p.parent.mkdir(parents=True, exist_ok=True)
    ev = {"at": now(), **ev}
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(ev, ensure_ascii=False) + "\n")
    return ev


def thread(events):
    """把事件流整理成批注列表：每条批注带回复和是否已处理。"""
    notes, by = [], {}
    for e in events:
        if e.get("type") == "comment":
            n = {**e, "replies": [], "done": False}
            notes.append(n)
            by[e["id"]] = n
        elif e.get("type") == "reply" and e.get("to") in by:
            by[e["to"]]["replies"].append(e)
            if e.get("done"):
                by[e["to"]]["done"] = True
        elif e.get("type") == "reopen" and e.get("to") in by:
            by[e["to"]]["done"] = False
    return notes


def ensure_item_file(root, it):
    """自动发现的成果第一次被批注或改状态时，落一个 .hub/items 文件。"""
    have = read_items(root).get(it["id"])
    if have:
        return have
    keep = {k: it.get(k) for k in ("id", "kind", "title", "path", "files", "stage", "source")}
    keep.update(created=now(), updated=now(), status=None)
    write_item(root, keep)
    return keep


def comment(root, it, text, anchor=None, by="用户"):
    ensure_item_file(root, it)
    return append_feedback(root, it["id"], {"type": "comment", "id": "f" + uuid.uuid4().hex[:8],
                                            "by": by, "text": text, "anchor": anchor})


def _marks(raw):
    """圈画：坐标是占图宽、高的比例（0–1）。类型 pen 涂画、rect 框、arrow 箭头、pin 点。不合规的丢掉。"""
    out = []
    for m in (raw if isinstance(raw, list) else [])[:80]:
        if not isinstance(m, dict) or m.get("t") not in ("pen", "rect", "arrow", "pin"):
            continue
        pts = []
        for p in (m.get("p") or [])[:600]:
            try:
                pts.append([round(min(1.0, max(0.0, float(p[0]))), 4), round(min(1.0, max(0.0, float(p[1]))), 4)])
            except (TypeError, ValueError, IndexError):
                pass
        if pts:
            out.append({"t": m["t"], "p": pts})
    return out


def review(root, it, notes, ok=(), overall="", by="用户"):
    """圈画审图：一次提交整批意见。每条一个 comment 事件（多了 img、marks、no、batch），最后一条 review 事件收尾；一次写进文件。"""
    files = it.get("files") or []
    batch, evs, nos = "r" + uuid.uuid4().hex[:8], [], {}
    for n in (notes if isinstance(notes, list) else [])[:300]:
        img = n.get("img")
        if img not in files:
            raise ValueError("意见里的图不在这个成果里，刷新页面再试")
        text, marks = str(n.get("text") or "").strip()[:4000], _marks(n.get("marks"))
        if not text and not marks:
            continue
        nos[img] = nos.get(img, 0) + 1
        try:
            st = os.stat(os.path.join(root, img))
            ver = f"{int(st.st_mtime)}-{st.st_size}"
        except OSError:
            ver = None
        evs.append({"type": "comment", "id": "f" + uuid.uuid4().hex[:8], "by": by, "text": text or "（只圈了位置，没写字）",
                    "anchor": img.rsplit("/", 1)[-1], "img": img, "v": ver, "no": nos[img], "marks": marks, "batch": batch})
    overall = str(overall or "").strip()[:4000]
    if overall:
        evs.append({"type": "comment", "id": "f" + uuid.uuid4().hex[:8], "by": by, "text": overall, "anchor": "整体意见", "batch": batch})
    ok = [f for f in (ok if isinstance(ok, list) else []) if f in files]
    if not evs and not ok:
        raise ValueError("还没有意见")
    evs.append({"type": "review", "batch": batch, "by": by, "n": len(evs), "ok": ok})
    ensure_item_file(root, it)
    p, t = fb_path(root, it["id"]), now()
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8") as f:
        f.write("".join(json.dumps({"at": t, **e}, ensure_ascii=False) + "\n" for e in evs))
    return {"batch": batch, "n": len(evs) - 1, "ok": len(ok)}


def reply(root, iid, fid, text, done=True, by="agent"):
    return append_feedback(root, iid, {"type": "reply", "to": fid, "by": by, "text": text, "done": bool(done)})


def set_status(root, it, status):
    if status not in STATUS and status is not None:
        raise ValueError("状态不对")
    cur = ensure_item_file(root, it)
    cur.update(status=status, updated=now())
    write_item(root, {**it, **cur})
    append_feedback(root, it["id"], {"type": "status", "by": "用户", "status": status})


# ---------- 汇总（扫描时调用） ----------

def collect(root, quick=False):
    """自动发现 + 登记的，合并；附上未处理批注数。"""
    found = {it["id"]: it for it in discover(root, quick)}
    mtimes = {iid: it["updated"] for iid, it in found.items()}
    regs = read_items(root)
    for reg in regs.values():
        _normalize(root, reg)
    # 旧版同一成果重复登记的：只显示最新一条（有批注或标记的照常显示）
    newest = sorted(regs.values(), key=lambda o: o.get("created") or "", reverse=True)
    for i, o in enumerate(newest):
        if not o.get("status") and not fb_path(root, o["id"]).exists() and any(_same_target(o, n) for n in newest[:i]):
            regs.pop(o["id"], None)
    for iid, reg in regs.items():
        base = found.get(iid, {})
        found[iid] = {**base, **{k: v for k, v in reg.items() if v is not None or k not in base}}
    for iid, it in found.items():
        if it.get("kind") == "folder" and os.path.isdir(os.path.join(root, it.get("path") or "")):
            it["entries"], it["n_files"] = folder_files(root, it["path"])
        if it.get("status") not in STATUS:
            it["status"] = None
        notes = thread(read_feedback(root, iid))
        it["n_open"] = sum(1 for n in notes if not n["done"])
        it["n_notes"] = len(notes)
        it["missing"] = bool(it.get("files")) and not os.path.exists(os.path.join(root, it["files"][0]))
        if it.get("kind") == "doc" and not it["missing"]:
            try:
                with open(os.path.join(root, it["files"][0]), encoding="utf-8", errors="replace") as f:
                    it["excerpt"] = f.read(600)
            except OSError:
                pass
    _dates(found, mtimes)
    return list(found.values())


def _epoch(s):
    """登记时间是 UTC、文件时间是本机时区，不能直接比字符串。"""
    try:
        return datetime.datetime.strptime(s.replace("Z", "+00:00"), "%Y-%m-%dT%H:%M:%S%z").timestamp()
    except (AttributeError, ValueError):
        return 0


def _dates(found, mtimes):
    """每条成果算哪一刻交付（when / ts，页面按日期分组）；2026-12-14 用户报：同一次交付的 PDF、PPTX 分在两处，PDF 还列了两遍。
    - 登记过的 = 最近一次登记；扫到的 = 文件改动时间（批注、标记不算改动）。
    - 登记了 PDF，同文件夹同名的 PPTX 等算一起交付（with = 登记的那条），除非之后又改过。
    - 扫到的和登记的是同一个成果：标 dup，列表里不重复出（有批注或标记的照常出）。"""
    regs = [it for it in found.values() if it.get("source") not in (AUTO, QUICK_SOURCE)]
    names = {}
    for it in regs:
        it["ts"] = _epoch(it.get("created"))
        fs = it.get("files") or []
        if len(fs) == 1 and it.get("kind") != "folder":
            k = os.path.splitext(fs[0])[0]
            if k not in names or names[k]["ts"] < it["ts"]:
                names[k] = it
    for iid, it in found.items():
        if it.get("source") == AUTO:
            it["ts"] = _epoch(mtimes.get(iid) or it.get("updated"))
            fs = it.get("files") or []
            if not it.get("status") and not it.get("n_notes") and any(
                    r.get("kind") == it["kind"] and (r.get("path") == it.get("path") or sorted(r.get("files") or []) == sorted(fs))
                    for r in regs):
                it["dup"] = True
            reg = names.get(os.path.splitext(fs[0])[0]) if len(fs) == 1 else None
            if reg and it["ts"] <= reg["ts"] + 3600:
                it["ts"], it["with"] = reg["ts"], reg["id"]
        elif "ts" not in it:
            it["ts"] = _epoch(it.get("created"))
        it["when"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(it["ts"])) if it["ts"] else None


def scan(db):
    db.execute("delete from items")
    for p in db.execute("select id, root, kind from projects where kind in ('project', 'quick')").fetchall():
        root = p["root"]
        if not root or hp.is_protected(root) or not os.path.isdir(root):
            continue
        try:
            its = collect(root, quick=p["kind"] == "quick")
        except OSError:
            continue
        for it in its:
            db.execute("insert or replace into items(pid, id, kind, title, path, stage, status, source, updated, "
                       "n_open, n_notes, data) values(?,?,?,?,?,?,?,?,?,?,?,?)",
                       (p["id"], it["id"], it["kind"], it.get("title"), it.get("path"), it.get("stage"),
                        it.get("status"), it.get("source"), it.get("updated") or it.get("created"),
                        it["n_open"], it["n_notes"], json.dumps(it, ensure_ascii=False)))


def find_root_for(path):
    """从某个路径往上找项目根（有 .hub/project.json 或 AGENTS.md）。"""
    d = os.path.abspath(path)
    if os.path.isfile(d):
        d = os.path.dirname(d)
    q = str(config.QUICK_DIR)
    if d == q or d.startswith(q + "/"):
        return None             # 随手问不是项目（产出靠自动发现收进「随手问」，见 discover(quick=True)）
    while d and d not in (str(config.HOME), "/"):
        if os.path.isfile(os.path.join(d, ".hub", "project.json")) or os.path.isfile(os.path.join(d, "AGENTS.md")):
            return d
        d = os.path.dirname(d)
    return None


# ---------- 查询（中台用） ----------

def _row(r):
    d = json.loads(r["data"])
    d["pid"] = r["pid"]
    return d


def _with_cover(rows, root):
    from . import thumbs
    for it in rows:
        it["cov"] = thumbs.cover_v(root, it["pid"], it)
    return rows


def q_project(db, pid):
    p = db.execute("select root from projects where id=?", (pid,)).fetchone()
    rows = [x for x in (_row(r) for r in db.execute("select pid, data from items where pid=?", (pid,))) if not x.get("dup")]
    rows.sort(key=_newest)
    return _with_cover(rows, p and p["root"])


def _newest(it):
    """新的在前；同一次交付里登记的那条在前，一起交付的跟在它后面。"""
    return -(it.get("ts") or 0), it.get("with") or it["id"], 1 if it.get("with") else 0, it.get("path") or ""


def q_counts(db):
    out = {}
    for r in db.execute("select pid, sum(source<>'自动发现'), sum(n_open), count(*) from items "
                        "where json_extract(data, '$.dup') is null group by pid"):
        out[r[0]] = {"delivered": r[1] or 0, "open": r[2] or 0, "total": r[3]}
    return out


def first_image(it):
    if it.get("kind") == "folder":
        return next((e["rel"] for e in it.get("entries") or [] if e.get("kind") == "image"), None)
    return next((f for f in it.get("files") or [] if kind_of(f) == "image"), None)


def q_recent(db, pid=None, limit=60, delivered_only=True):
    """最近交付：agent 用 hub add 登记的（连同一起交付的同名文件），按交付时间倒序；delivered_only=False 时也给自动发现的。"""
    sql = ("select i.pid, i.data, p.name, p.root from items i join projects p on p.id=i.pid where 1=1"
           + (" and i.pid=?" if pid else ""))
    args = (pid,) if pid else ()
    rows = []
    for r in db.execute(sql, args):
        it = json.loads(r["data"])
        if it.get("dup"):
            continue
        it["pid"], it["project"] = r["pid"], r["name"]
        it["delivered"] = it.get("source") != AUTO or bool(it.get("with"))
        it["thumb"] = first_image(it)
        it["root"] = r["root"]
        if not it["thumb"] and it.get("kind") in ("pdf", "html", "file", "video"):
            from . import thumbs
            c = thumbs.current(r["pid"], it["id"])
            it["cover"] = bool(c and os.path.getsize(c) > 0)
        rows.append(it)
    rows.sort(key=_newest)
    if delivered_only:
        rows = [x for x in rows if x["delivered"]]
    rows = rows[:limit]
    from . import thumbs
    for it in rows:                 # 封面版本只给要返回的几条算（要 stat 文件）
        it["cov"] = thumbs.cover_v(it.pop("root"), it["pid"], it)
    return rows


def q_item(db, pid, iid):
    r = db.execute("select pid, data from items where pid=? and id=?", (pid, iid)).fetchone()
    p = db.execute("select id, name, root from projects where id=?", (pid,)).fetchone()
    if not r or not p:
        return None
    it = _row(r)
    vs = {}                                  # 图片的版本（修改时间-大小）：远程按屏幕大小取的图带上它，设备上就能缓存
    for rel in (it.get("files") or [])[:500] if it.get("kind") in ("image", "gallery") else []:
        try:
            st = os.stat(os.path.join(p["root"] or "", rel))
            vs[rel] = f"{int(st.st_mtime)}-{st.st_size}"
        except OSError:
            pass
    it["vs"] = vs
    return {"item": it, "project": dict(p), "notes": thread(read_feedback(p["root"], iid)),
            "history": [e for e in read_feedback(p["root"], iid) if e.get("type") == "status"]}


def q_inbox(db, pid=None):
    """未处理的批注（给 agent）和待审成果（给用户）。"""
    notes, pending = [], []
    sql = "select i.pid, i.data, p.name, p.root from items i join projects p on p.id=i.pid where i.n_open>0"
    args = ()
    if pid:
        sql += " and i.pid=?"
        args = (pid,)
    for r in db.execute(sql + " order by i.updated desc", args):
        it = json.loads(r["data"])
        if it.get("n_open"):
            for n in thread(read_feedback(r["root"], it["id"])):
                if not n["done"]:
                    notes.append({"pid": r["pid"], "project": r["name"], "root": r["root"], "item_id": it["id"],
                                  "item_title": it.get("title"), "item_path": it.get("path"), "kind": it.get("kind"),
                                  **{k: n.get(k) for k in ("id", "at", "by", "text", "anchor", "type", "img", "marks", "no", "batch", "v")},
                                  "replies": n["replies"]})
    notes.sort(key=lambda n: n["at"] or "")
    return {"notes": notes, "pending": pending}


def get_raw(db, pid, iid):
    r = db.execute("select data from items where pid=? and id=?", (pid, iid)).fetchone()
    p = db.execute("select root from projects where id=?", (pid,)).fetchone()
    if not r or not p:
        raise ValueError("没有这个成果")
    return p["root"], json.loads(r["data"])
