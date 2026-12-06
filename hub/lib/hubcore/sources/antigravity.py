"""Antigravity（IDE 与 CLI 各一套目录）。

正文来源，按优先级：
1. conversations/<对话号>.db：新版对话库（SQLite，steps 表每步一条 protobuf，未加密）。
   用户输入 step_type=14 → 字段 19.3.1；助手回答 step_type=15 → 字段 20.1（20.3 是思考、20.7 是工具调用，不取）；
   时间 = 字段 5.1.1（秒）。字段含义 2026-11-28 用同一会话的搜索索引按字数对照确认。
2. conversation_summaries.db 的搜索索引 conversations_fts（旧版 .pb 对话是加密的，只能靠它；新会话常常缺索引）。
3. 都没有：只显示预览。
另有 brain/<对话号>/ 下它生成的 md 文档（任务、实施计划、走查）。
"""
import datetime
import json
import os
import sqlite3
from urllib.parse import unquote, urlparse

from .. import config, db as hdb
from . import iso_text, short_title

DOC_ORDER = ("task.md", "implementation_plan.md", "walkthrough.md")


def _cwd(uris):
    try:
        lst = json.loads(uris) if uris else []
    except ValueError:
        lst = [uris]
    for u in lst if isinstance(lst, list) else []:
        if isinstance(u, str) and u.startswith("file://"):
            return unquote(urlparse(u).path)
    return None


def _docs(brain):
    out = []
    if not brain.is_dir():
        return out
    names = sorted((p.name for p in brain.glob("*.md")),
                   key=lambda n: (DOC_ORDER.index(n) if n in DOC_ORDER else 9, n))
    for n in names:
        p = brain / n
        try:
            out.append((str(p), p.read_text(encoding="utf-8", errors="replace")[:config.DOC_LIMIT],
                        p.stat().st_mtime))
        except OSError:
            pass
    return out


def _split(body, offsets):
    """offsets 形如 [[步骤号, 字节偏移], ...]；按字节偏移把正文切成每一步。"""
    try:
        offs = json.loads(offsets) if offsets else []
    except ValueError:
        return []
    raw = (body or "").encode("utf-8")
    out = []
    for i, (step, start) in enumerate(offs):
        end = offs[i + 1][1] if i + 1 < len(offs) else len(raw)
        text = raw[start:end].decode("utf-8", errors="replace").strip()
        if text:
            out.append((step, text))
    return out


# ---------- 新版对话库（protobuf，按字段号取值，不依赖 .proto 定义） ----------

def _varint(b, i):
    shift = r = 0
    while True:
        x = b[i]
        i += 1
        r |= (x & 0x7f) << shift
        shift += 7
        if not x & 0x80:
            return r, i


def _fields(b):
    """把一段 protobuf 拆成 [(字段号, 值)]；值是整数或 bytes。解析失败返回 []。"""
    out, i = [], 0
    try:
        while i < len(b):
            k, i = _varint(b, i)
            f, w = k >> 3, k & 7
            if f == 0:
                return []
            if w == 0:
                v, i = _varint(b, i)
            elif w == 1:
                v, i = None, i + 8
            elif w == 5:
                v, i = None, i + 4
            elif w == 2:
                n, i = _varint(b, i)
                v, i = b[i:i + n], i + n
                if i > len(b):
                    return []
            else:
                return []
            out.append((f, v))
    except IndexError:
        return []
    return out


def _pb_get(b, path):
    vals = [b]
    for f in path:
        vals = [v for x in vals if isinstance(x, (bytes, bytearray)) for k, v in _fields(x) if k == f]
    return vals


def _pb_text(b, path):
    return "\n".join(t for t in (bytes(v).decode("utf-8", errors="replace").strip()
                                 for v in _pb_get(b, path) if isinstance(v, (bytes, bytearray))) if t)


def _pb_time(b, fallback):
    sec = next((v for v in _pb_get(b, (5, 1, 1)) if isinstance(v, int)), None)
    if not sec:
        return fallback
    return datetime.datetime.fromtimestamp(sec, datetime.timezone.utc).isoformat().replace("+00:00", "Z")


STEP_USER, STEP_AGENT = 14, 15


def conversation_db_rows(dirs, cid, ts):
    """读 conversations/<cid>.db；没有或读不出用户/助手的话返回 []。"""
    for d in dirs:
        f = d / "conversations" / f"{cid}.db"
        if not f.is_file():
            continue
        try:
            src = sqlite3.connect(f"file:{f}?mode=ro", uri=True, timeout=5)
            steps = src.execute("select step_type, step_payload from steps where step_type in (?,?) order by idx",
                                (STEP_USER, STEP_AGENT)).fetchall()
            src.close()
        except sqlite3.Error:
            continue
        rows, last = [], None
        for typ, p in steps:
            if not p:
                continue
            role, text = (("user", _pb_text(p, (19, 3, 1))) if typ == STEP_USER
                          else ("assistant", _pb_text(p, (20, 1))))
            if not text:
                continue
            if last and last[0] == role == "assistant":
                last[2] += "\n\n" + text
                continue
            last = [role, _pb_time(p, ts), text]
            rows.append(last)
        if any(r[0] == "user" for r in rows):
            return [tuple(r) for r in rows]
    return []


def conversation_rows(srcs, cid, ts):
    """从 Antigravity 自己的搜索索引还原对话：用户、助手按步骤号交错。"""
    for src in srcs:
        try:
            chunks = src.execute("select chunk_index, user_body, agent_body, user_step_byte_offsets u, "
                                 "agent_step_byte_offsets a from conversations_fts where conversation_id=? "
                                 "and chunk_index>=0 order by chunk_index", (cid,)).fetchall()
        except Exception:
            continue
        if not chunks:
            continue
        steps = []
        for c in chunks:
            steps += [(st, 0, "user", t) for st, t in _split(c["user_body"], c["u"])]
            steps += [(st, 1, "assistant", t) for st, t in _split(c["agent_body"], c["a"])]
        steps.sort()
        rows, last = [], None
        for st, _, role, text in steps:
            if last and last[0] == role and role == "assistant":      # 同一轮里连续的助手片段并成一条
                last[2] += "\n\n" + text
                continue
            last = [role, ts, text]
            rows.append(last)
        return [tuple(r) for r in rows]
    return []


def scan(db, res, full, stats):
    """IDE 与 CLI 两套库里同一个对话会各存一份（编号相同）：按编号去重，取较新的那份。"""
    best = {}       # cid -> (row dict, cols, 目录)
    srcs = {}
    for d in config.ANTIGRAVITY_DIRS:
        f = d / "conversation_summaries.db"
        if not f.exists():
            continue
        src = hdb.ro_connect(f)
        srcs[d] = src
        cols = {r[1] for r in src.execute("pragma table_info(conversation_summaries)")}
        for r in src.execute("select * from conversation_summaries"):
            r = dict(r)
            if (r.get("nesting_depth") or 0) > 0:
                continue
            cid = r["conversation_id"]
            mt = iso_text(r.get("last_modified_time")) or ""
            if cid not in best or mt > (iso_text(best[cid][0].get("last_modified_time")) or ""):
                best[cid] = (r, cols, d)

    seen = set()
    for cid, (r, cols, d) in best.items():
        key = f"antigravity:{cid}"
        seen.add(key)
        brain = next((x / "brain" / cid for x in [d] + config.ANTIGRAVITY_DIRS if (x / "brain" / cid).is_dir()),
                     d / "brain" / cid)
        try:
            bm = int(brain.stat().st_mtime) if brain.exists() else 0
        except OSError:
            bm = 0
        cm = 0
        for x in [d] + config.ANTIGRAVITY_DIRS:
            for suf in (".db", ".db-wal"):
                try:
                    cm = max(cm, int((x / "conversations" / f"{cid}{suf}").stat().st_mtime))
                except OSError:
                    pass
        sig = f"v3|{r.get('last_modified_time')}|{r.get('step_count', '')}|{bm}|{cm}"
        old = db.execute("select sig from sessions where key=?", (key,)).fetchone()
        if not full and old and old["sig"] == sig:
            stats["unchanged"] += 1
            continue
        hdb.clear_session(db, key)
        updated = iso_text(r.get("last_modified_time")) or iso_text(r.get("last_user_input_time"))
        rows, files = [], []
        preview = r.get("preview") or ""
        order = [srcs[d]] + [x for k, x in srcs.items() if k != d] if d in srcs else list(srcs.values())
        conv = (conversation_db_rows([d] + [x for x in config.ANTIGRAVITY_DIRS if x != d], cid, updated)
                or conversation_rows(order, cid, updated))
        if conv:
            rows += conv
        elif preview:
            rows.append(("note", updated, preview))
        for path, text, _ in _docs(brain):
            rows.append(("doc", updated, f"# {os.path.basename(path)}\n\n{text}"))
            files.append((path, "文档", updated))
        hdb.add_rows(db, key, 0, rows)
        hdb.add_files(db, key, files)
        cwd = _cwd(r.get("workspace_uris"))
        title = r.get("title") or short_title(preview) or "（无标题）"
        hdb.upsert_session(db, {
            "key": key, "agent": "antigravity", "sid": cid, "cwd": cwd, "project_id": res.resolve(cwd),
            "title": short_title(title, 80), "started": None, "updated": updated,
            "n_user": sum(1 for x in conv if x[0] == "user") if conv else None,
            "n_msgs": sum(1 for x in conv if x[0] in ("user", "assistant")) if conv else r.get("step_count"),
            "resume": None, "archived": 0, "sig": sig, "state": None,
        })
        stats["indexed"] += 1
    for src in srcs.values():
        src.close()
    for (key,) in db.execute("select key from sessions where agent like 'antigravity%'").fetchall():
        if key not in seen:
            hdb.clear_session(db, key)
            db.execute("delete from sessions where key=?", (key,))
            stats["removed"] += 1
