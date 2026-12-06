"""Claude Code：~/.claude/projects/<编码路径>/<会话号>.jsonl，一个文件一个会话，只追加。

增量：记住文件 inode 和已读字节数，下次只读新增部分。文件变小或换了 inode 就整份重读。
不入库：思考过程、工具输出、子 agent（sidechain）、系统注入的元消息。
"""
import json
import re

from .. import config, db as hdb
from . import iso_text, one_line, short_title

CMD_RE = re.compile(r"<command-name>(.*?)</command-name>", re.S)
ARGS_RE = re.compile(r"<command-args>(.*?)</command-args>", re.S)
SKIP_PREFIX = ("<local-command", "<system-reminder", "<command-message", "Caveat:")
WRITE_TOOLS = {"Write": "写入", "Edit": "修改", "MultiEdit": "修改", "NotebookEdit": "修改"}
LABEL_KEYS = ("file_path", "notebook_path", "path", "command", "pattern", "url", "query",
              "skill", "description", "prompt", "action")


def tool_label(name, inp):
    if isinstance(inp, dict):
        for k in LABEL_KEYS:
            v = inp.get(k)
            if isinstance(v, str) and v.strip():
                return f"{name} · {one_line(v)}"
    return name


def _user_rows(text, ts):
    t = text.strip()
    if not t:
        return []
    if "<command-name>" in t[:300]:
        m = CMD_RE.search(t)
        a = ARGS_RE.search(t)
        cmd = m.group(1).strip() if m else ""
        args = a.group(1).strip() if a else ""
        return [("note", ts, f"{cmd} {args}".strip())] if cmd else []
    if t.startswith(SKIP_PREFIX):
        return []
    return [("user", ts, t)]


def parse_lines(lines, st):
    rows, files = [], []
    for line in lines:
        if not line.strip():
            continue
        try:
            d = json.loads(line)
        except ValueError:
            st["bad"] = st.get("bad", 0) + 1
            continue
        t = d.get("type")
        if t == "ai-title" and d.get("aiTitle"):
            st["title_ai"] = d["aiTitle"]
            continue
        if t == "custom-title":
            v = d.get("customTitle") or d.get("title")
            if v:
                st["title_custom"] = v
            continue
        if t not in ("user", "assistant") or d.get("isSidechain"):
            continue
        ts = iso_text(d.get("timestamp"))
        if ts:
            st["started"] = st.get("started") or ts
            st["updated"] = ts
        if not st.get("cwd") and d.get("cwd"):
            st["cwd"] = d["cwd"]
        msg = d.get("message") or {}
        c = msg.get("content")
        if t == "user":
            if d.get("isMeta") or d.get("isVisibleInTranscriptOnly"):
                continue
            if d.get("isCompactSummary"):
                rows.append(("note", ts, "（上下文已压缩）"))
                continue
            if isinstance(c, str):
                new = _user_rows(c, ts)
            else:
                new = []
                for b in c or []:
                    bt = b.get("type")
                    if bt == "text":
                        new += _user_rows(b.get("text") or "", ts)
                    elif bt == "image":
                        new.append(("note", ts, "[图片]"))
            for r in new:
                if r[0] == "user":
                    st["n_user"] = st.get("n_user", 0) + 1
                    st["first_user"] = st.get("first_user") or r[2][:200]
            rows += new
        else:
            if d.get("isApiErrorMessage"):
                continue
            for b in c if isinstance(c, list) else []:
                bt = b.get("type")
                if bt == "text" and (b.get("text") or "").strip():
                    rows.append(("assistant", ts, b["text"]))
                elif bt == "tool_use":
                    name, inp = b.get("name") or "工具", b.get("input") or {}
                    rows.append(("tool", ts, tool_label(name, inp)))
                    if name in WRITE_TOOLS and isinstance(inp, dict):
                        fp = inp.get("file_path") or inp.get("notebook_path")
                        if fp:
                            files.append((fp, WRITE_TOOLS[name], ts))
    return rows, files


def scan(db, res, full, stats):
    root = config.CLAUDE_PROJECTS
    if not root.is_dir():
        return
    for f in sorted(root.glob("*/*.jsonl")):
        sid = f.stem
        key = "claude:" + sid
        try:
            fs = f.stat()
        except OSError:
            continue
        row = db.execute("select state from sessions where key=?", (key,)).fetchone()
        st = json.loads(row["state"]) if row and row["state"] else None
        if not full and st and st.get("ino") == fs.st_ino and st.get("offset") == fs.st_size:
            stats["unchanged"] += 1
            continue
        if full or not st or st.get("ino") != fs.st_ino or fs.st_size < st.get("offset", 0):
            hdb.clear_session(db, key)
            st = {"ino": fs.st_ino, "offset": 0, "next_seq": 0}
        with open(f, "rb") as fh:
            fh.seek(st["offset"])
            chunk = fh.read()
        end = chunk.rfind(b"\n")
        if end < 0:
            continue
        chunk = chunk[:end + 1]
        rows, files = parse_lines(chunk.decode("utf-8", errors="replace").split("\n"), st)
        st["next_seq"] = hdb.add_rows(db, key, st["next_seq"], rows)
        hdb.add_files(db, key, files)
        st["offset"] += len(chunk)
        st["n_msgs"] = st.get("n_msgs", 0) + sum(1 for r in rows if r[0] in ("user", "assistant"))
        stats["bad_lines"] += st.pop("bad", 0)
        if not st.get("n_user") and not st.get("title_ai"):
            # 空会话（开了没说话）：记下读到哪里，但不列出
            db.execute("insert or replace into sessions(key,agent,sid,state) values(?,?,?,?)",
                       (key, "claude", sid, json.dumps(st, ensure_ascii=False)))
            continue
        title = st.get("title_custom") or st.get("title_ai") or short_title(st.get("first_user")) or "（无标题）"
        hdb.upsert_session(db, {
            "key": key, "agent": "claude", "sid": sid, "cwd": st.get("cwd"),
            "project_id": res.resolve(st.get("cwd")),
            "title": title, "started": st.get("started"), "updated": st.get("updated"),
            "n_user": st.get("n_user", 0), "n_msgs": st.get("n_msgs", 0),
            "resume": f"claude --resume {sid}", "archived": 0,
            "sig": f"{fs.st_ino}:{st['offset']}", "state": json.dumps(st, ensure_ascii=False),
        })
        stats["indexed"] += 1
