"""Codex：线程清单在 state_N.sqlite 的 threads 表；内容优先读 thread_history_N.sqlite 的
thread_items（结构化，所有线程都在），没有时退回读 sessions/ 下的 rollout 文件。

增量：线程的 updated_at_ms 和条目数不变就跳过；变了整条线程重读（线程不大）。
子 agent 线程不单列。
"""
import json
import os
import re

from .. import config, db as hdb
from . import iso_ms, one_line, short_title


def _latest(pattern):
    best, n = None, -1
    for p in config.CODEX_HOME.glob(pattern):
        m = re.search(r"_(\d+)\.sqlite$", p.name)
        if m and int(m.group(1)) > n:
            best, n = p, int(m.group(1))
    return best


def _index_names():
    names = {}
    f = config.CODEX_HOME / "session_index.jsonl"
    try:
        for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get("id") and d.get("thread_name"):
                names[d["id"]] = d["thread_name"]
    except OSError:
        pass
    return names


def _item_rows(item_type, d, ts):
    rows, files = [], []
    if item_type == "userMessage":
        texts = []
        for c in d.get("content") or []:
            if c.get("type") == "text" and (c.get("text") or "").strip():
                texts.append(c["text"])
            elif c.get("type") in ("localImage", "image"):
                rows.append(("note", ts, "[图片]"))
        if texts:
            rows.append(("user", ts, "\n".join(texts)))
    elif item_type == "agentMessage":
        if (d.get("text") or "").strip():
            rows.append(("assistant", ts, d["text"]))
    elif item_type == "commandExecution":
        cmd = d.get("command")
        if isinstance(cmd, list):
            cmd = " ".join(map(str, cmd))
        rows.append(("tool", ts, f"命令 · {one_line(cmd)}"))
    elif item_type == "fileChange":
        paths = []
        for ch in d.get("changes") or []:
            p = ch.get("path")
            if p:
                kind = (ch.get("kind") or {}).get("type") if isinstance(ch.get("kind"), dict) else ch.get("kind")
                paths.append(p)
                files.append((p, {"add": "新建", "delete": "删除"}.get(kind, "修改"), ts))
        rows.append(("tool", ts, "改文件 · " + ", ".join(os.path.basename(p) for p in paths[:6])))
    elif item_type == "mcpToolCall":
        rows.append(("tool", ts, f"{d.get('server') or ''}.{d.get('tool') or ''}".strip(".")))
    elif item_type == "webSearch":
        rows.append(("tool", ts, f"搜索 · {one_line(d.get('query'))}"))
    elif item_type == "imageView":
        rows.append(("tool", ts, f"看图 · {d.get('path') or ''}"))
    elif item_type == "imageGeneration":
        rows.append(("note", ts, f"生成图片 · {d.get('savedPath') or ''}"))
    elif item_type in ("subAgentActivity", "collabAgentToolCall"):
        rows.append(("tool", ts, "子 agent"))
    elif item_type == "contextCompaction":
        rows.append(("note", ts, "（上下文已压缩）"))
    return rows, files


def _rollout_rows(path):
    """退路：读 rollout jsonl 的 response_item 消息。跳过注入的环境说明。"""
    rows = []
    try:
        fh = open(path, encoding="utf-8", errors="replace")
    except OSError:
        return rows
    with fh:
        for line in fh:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get("type") != "response_item":
                continue
            p = d.get("payload") or {}
            ts = d.get("timestamp")
            if p.get("type") == "message" and p.get("role") in ("user", "assistant"):
                text = "\n".join(c.get("text") or "" for c in p.get("content") or []
                                 if c.get("type") in ("input_text", "output_text"))
                t = text.strip()
                if not t or (p["role"] == "user" and (t.startswith("<") or t.startswith("# AGENTS.md"))):
                    continue
                rows.append((p["role"], ts, t))
            elif p.get("type") in ("function_call", "custom_tool_call"):
                rows.append(("tool", ts, p.get("name") or "工具"))
    return rows


def scan(db, res, full, stats):
    state_db = _latest("state_*.sqlite")
    if not state_db:
        return
    hist_db = _latest("thread_history_*.sqlite")
    sdb = hdb.ro_connect(state_db)
    hdb_ = hdb.ro_connect(hist_db) if hist_db else None
    cols = {r[1] for r in sdb.execute("pragma table_info(threads)")}
    names = _index_names()
    counts = {}
    if hdb_:
        counts = {r[0]: (r[1], r[2]) for r in hdb_.execute(
            "select thread_id, count(*), max(updated_at_ordinal) from thread_items group by thread_id")}

    def col(r, c):
        return r[c] if c in cols else None

    seen_keys = set()
    for r in sdb.execute("select * from threads"):
        source = col(r, "source") or ""
        if "subagent" in source:
            continue
        tid = r["id"]
        key = "codex:" + tid
        seen_keys.add(key)
        upd_ms = col(r, "updated_at_ms") or (col(r, "updated_at") or 0) * 1000
        sig = f"{upd_ms}|{counts.get(tid)}|{col(r, 'archived')}"
        old = db.execute("select sig from sessions where key=?", (key,)).fetchone()
        if not full and old and old["sig"] == sig:
            stats["unchanged"] += 1
            continue
        hdb.clear_session(db, key)
        rows, files = [], []
        if hdb_ and tid in counts:
            for it in hdb_.execute("select item_type, item_json, created_at_ms from thread_items "
                                   "where thread_id=? order by rollout_ordinal, created_at_ms", (tid,)):
                try:
                    d = json.loads(it["item_json"])
                except ValueError:
                    stats["bad_lines"] += 1
                    continue
                rr, ff = _item_rows(it["item_type"], d, iso_ms(it["created_at_ms"]))
                rows += rr
                files += ff
        elif col(r, "rollout_path") and os.path.exists(r["rollout_path"]):
            rows = _rollout_rows(r["rollout_path"])
        hdb.add_rows(db, key, 0, rows)
        hdb.add_files(db, key, files)
        users = [x for x in rows if x[0] == "user"]
        title = (col(r, "name") or col(r, "title") or names.get(tid)
                 or short_title(users[0][2] if users else "") or "（无标题）")
        created_ms = col(r, "created_at_ms") or (col(r, "created_at") or 0) * 1000
        hdb.upsert_session(db, {
            "key": key, "agent": "codex", "sid": tid, "cwd": col(r, "cwd"),
            "project_id": res.resolve(col(r, "cwd")),
            "title": short_title(title, 80), "started": iso_ms(created_ms), "updated": iso_ms(upd_ms),
            "n_user": len(users), "n_msgs": sum(1 for x in rows if x[0] in ("user", "assistant")),
            "resume": f"codex resume {tid}", "archived": 1 if col(r, "archived") else 0,
            "sig": sig, "state": None,
        })
        stats["indexed"] += 1
    # Codex 里已删除的线程
    for (key,) in db.execute("select key from sessions where agent='codex'").fetchall():
        if key not in seen_keys:
            hdb.clear_session(db, key)
            db.execute("delete from sessions where key=?", (key,))
            stats["removed"] += 1
    sdb.close()
    if hdb_:
        hdb_.close()
