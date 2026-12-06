"""扫描三家记录 → 登记项目 → 会话入库；以及中台用到的查询。"""
import collections
import json
import os
import threading
import time

from . import db as hdb
from . import projects as hp
from .sources import antigravity, claude, codex

SOURCES = (("claude", claude), ("codex", codex), ("antigravity", antigravity))
_lock = threading.Lock()


def scan(db, full=False):
    """返回统计（只有数字，不含任何内容）。"""
    with _lock:
        t0 = time.time()
        if full:
            for t in ("sessions", "messages", "files", "fts"):
                db.execute(f"delete from {t}")
            for r in db.execute("select key, data from summaries where data is not null").fetchall():
                d = json.loads(r["data"])
                text = "\n".join([d.get("title", ""), d.get("topic", "")] + [str(x) for k in ("points", "decisions", "outputs", "todo") for x in d.get(k) or []])
                db.execute("insert into fts(text,key,seq) values(?,?,-2)", (text, r["key"]))
        res = hp.Resolver(db)
        stats = collections.Counter()
        errors = []
        for name, mod in SOURCES:
            try:
                mod.scan(db, res, full, stats)
            except Exception as e:      # 一家出错不影响其他家；只记类型，不记内容
                errors.append(f"{name}: {type(e).__name__}")
        # 重新归属：项目可能刚被收入、改名或搬走
        for r in db.execute("select distinct cwd from sessions where title is not null").fetchall():
            pid = res.resolve(r["cwd"])
            db.execute("update sessions set project_id=? where title is not null and "
                       "(cwd=? or (cwd is null and ? is null))", (pid, r["cwd"], r["cwd"]))
        db.execute("delete from projects")
        for pid, p in res.seen.items():
            last = db.execute("select max(updated) from sessions where project_id=?", (pid,)).fetchone()[0]
            db.execute("insert into projects(id,root,name,kind,created,last_active) values(?,?,?,?,?,?)",
                       (pid, p["root"], p["name"], p["kind"], p["created"], last))
        try:
            from . import items as hitems
            hitems.scan(db)
        except Exception as e:
            errors.append(f"items: {type(e).__name__}")
        hdb.meta_set(db, "last_scan", {"at": hp.now_iso(), "seconds": round(time.time() - t0, 2),
                                        "stats": dict(stats), "errors": errors})
        db.commit()
        return {"seconds": round(time.time() - t0, 2), "stats": dict(stats), "errors": errors}


# ---------- 查询 ----------

def overview(db):
    projects = []
    for p in db.execute("select * from projects order by last_active desc nulls last"):
        by_agent = {r[0]: r[1] for r in db.execute(
            "select agent, count(*) from sessions where project_id=? and title is not null group by agent", (p["id"],))}
        projects.append({**dict(p), "sessions": by_agent, "total": sum(by_agent.values()),
                         "exists": bool(p["root"] and (hp.is_protected(p["root"]) or os.path.isdir(p["root"])))})
    totals = {r[0]: r[1] for r in db.execute(
        "select agent, count(*) from sessions where title is not null group by agent")}
    from . import items as hitems
    ic = hitems.q_counts(db)
    for p in projects:
        p["items"] = ic.get(p["id"], {"delivered": 0, "open": 0, "total": 0})
        rec = hitems.q_recent(db, p["id"], 6, delivered_only=False)
        p["thumbs"] = [{"id": x["id"], "rel": x["thumb"], "v": x.get("cov"), "title": x.get("title")} for x in rec
                       if x["thumb"] or x.get("cover")][:3]
        t = db.execute("select s.title, m.data from sessions s left join summaries m on m.key=s.key "
                       "where s.project_id=? and s.title is not null order by s.updated desc limit 1", (p["id"],)).fetchone()
        if t:
            sd = json.loads(t["data"]) if t["data"] else {}
            p["latest"] = sd.get("topic") or sd.get("title") or t["title"]
    sm = db.execute("select count(*) from summaries where data is not null").fetchone()[0]
    return {"projects": projects, "totals": totals, "last_scan": hdb.meta_get(db, "last_scan"),
            "summaries": {"done": sm, "auto": bool(hp.load_settings().get("summaries_auto")),
                          "last": hdb.meta_get(db, "last_summary")}}


def project(db, pid):
    p = db.execute("select * from projects where id=?", (pid,)).fetchone()
    if not p:
        return None
    sessions = []
    for r in db.execute(
            "select s.key, s.agent, s.sid, s.cwd, s.title, s.started, s.updated, s.n_user, s.n_msgs, s.resume, "
            "s.archived, m.data sdata from sessions s left join summaries m on m.key=s.key "
            "where s.project_id=? and s.title is not null order by s.updated desc nulls last", (pid,)):
        d = dict(r)
        sd = json.loads(d.pop("sdata")) if d.get("sdata") else None
        d["topic"] = sd.get("topic") if sd else None
        d["stitle"] = sd.get("title") if sd else None
        sessions.append(d)
    from . import summarize
    from . import items as hitems
    return {"project": dict(p), "sessions": sessions, "summaries_on": summarize.switch_state(db, pid),
            "items": hitems.q_project(db, pid), "recent": hitems.q_recent(db, pid, 12, delivered_only=False),
            "status": hp.status_section(p["root"]) if p["kind"] == "project" else None,
            "exists": bool(p["root"] and (hp.is_protected(p["root"]) or os.path.isdir(p["root"]))),
            "removed": [{"id": k, **v} for k, v in hp.removed_projects().items()] if pid == "bucket:removed" else None}


def session(db, key, start=None, limit=400):
    s = db.execute("select key, agent, sid, project_id, cwd, title, started, updated, n_user, n_msgs, "
                   "resume, archived from sessions where key=?", (key,)).fetchone()
    if not s:
        return None
    lo, hi = db.execute("select min(seq), max(seq) from messages where key=?", (key,)).fetchone()
    if start is None:
        start = lo or 0
    elif start < 0:                 # 负数 = 最后这么多条（手机打开会话直接看最新）
        start = max(lo or 0, (hi or 0) + start + 1)
    rows = [dict(r) for r in db.execute(
        "select seq, role, ts, text from messages where key=? and seq>=? order by seq limit ?", (key, start, limit))]
    files = [dict(r) for r in db.execute(
        "select path, action, max(ts) ts, count(*) n from files where key=? group by path, action order by ts", (key,))]
    proj = db.execute("select id, name, kind from projects where id=?", (s["project_id"],)).fetchone()
    sm = db.execute("select at, model, path, data, updated from summaries where key=?", (key,)).fetchone()
    summary = None
    if sm and sm["data"]:
        summary = {**json.loads(sm["data"]), "at": sm["at"], "model": sm["model"], "path": sm["path"],
                   "stale": sm["updated"] != s["updated"]}
    return {"session": dict(s), "project": dict(proj) if proj else None, "messages": rows,
            "files": files, "min_seq": lo, "max_seq": hi, "summary": summary}


def _snippet(text, terms, width=40):
    low = text.lower()
    pos = min([i for i in (low.find(t.lower()) for t in terms) if i >= 0] or [0])
    a, b = max(0, pos - width), min(len(text), pos + width * 2)
    s = text[a:b].replace("\n", " ")
    for t in sorted(terms, key=len, reverse=True):
        i = s.lower().find(t.lower())
        if i >= 0:
            s = s[:i] + "\x02" + s[i:i + len(t)] + "\x03" + s[i + len(t):]
    return ("…" if a else "") + s + ("…" if b < len(text) else "")


def search(db, q, pid=None, limit=40):
    terms = [t for t in q.split() if t]
    if not terms:
        return []
    if all(len(t) >= 3 for t in terms):
        match = " AND ".join('"' + t.replace('"', '""') + '"' for t in terms)
        hits = db.execute("select key, seq, text from fts where fts match ? limit 3000", (match,)).fetchall()
    else:   # 两个字的中文词：三字组索引查不了，直接扫
        cond = " and ".join("instr(lower(text), lower(?))>0" for _ in terms)
        hits = db.execute(f"select key, seq, text from messages where role in ('user','assistant','doc','note') "
                          f"and {cond} limit 3000", terms).fetchall()
        titles = db.execute(f"select key, -1 as seq, title as text from sessions where title is not null and "
                            f"{cond.replace('text', 'title')}", terms).fetchall()
        sums = db.execute(f"select key, -2 as seq, data as text from summaries where data is not null and "
                          f"{cond.replace('text', 'data')}", terms).fetchall()
        hits = list(titles) + list(sums) + list(hits)
    by = collections.OrderedDict()
    for h in hits:
        by.setdefault(h["key"], []).append(h)
    out = []
    for key, hs in by.items():
        s = db.execute("select key, agent, title, updated, project_id from sessions where key=? and title is not null",
                       (key,)).fetchone()
        if not s or (pid and s["project_id"] != pid):
            continue
        p = db.execute("select name from projects where id=?", (s["project_id"],)).fetchone()
        hs = sorted(hs, key=lambda h: h["seq"])
        def snip(h):
            t = h["text"]
            if h["seq"] == -2 and t.startswith("{"):
                try:
                    d = json.loads(t)
                    t = "\n".join([d.get("title", ""), d.get("topic", "")] + [str(x) for k in ("points", "decisions", "outputs", "todo") for x in d.get(k) or []])
                except ValueError:
                    pass
            return _snippet(t, terms)
        hs = [h for h in hs if h["seq"] != -1] + [h for h in hs if h["seq"] == -1]
        out.append({**dict(s), "project_name": p["name"] if p else None, "count": len(hs),
                    "hits": [{"seq": h["seq"], "snippet": snip(h)} for h in hs[:3]]})
    out.sort(key=lambda x: x["updated"] or "", reverse=True)
    return out[:limit]
