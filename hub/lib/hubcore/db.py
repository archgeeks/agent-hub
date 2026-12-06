"""索引库。只是缓存：删掉后 `hub scan --rebuild` 可重建。"""
import json
import sqlite3

from . import config

SCHEMA = """
create table if not exists projects(
  id text primary key, root text, name text, kind text,
  created text, last_active text);
create table if not exists project_paths(path text primary key, project_id text);
create table if not exists sessions(
  key text primary key, agent text, sid text, project_id text, cwd text,
  title text, started text, updated text, n_user int, n_msgs int,
  resume text, archived int default 0, sig text, state text);
create index if not exists i_sess_proj on sessions(project_id, updated);
create table if not exists messages(
  key text, seq int, role text, ts text, text text,
  primary key(key, seq)) without rowid;
create table if not exists files(key text, path text, action text, ts text);
create index if not exists i_files on files(key);
create table if not exists meta(k text primary key, v text);
create table if not exists items(
  pid text, id text, kind text, title text, path text, stage text, status text, source text,
  updated text, n_open int, n_notes int, data text, primary key(pid, id));
create table if not exists summaries(
  key text primary key, updated text, n_msgs int, at text, model text, path text, data text);
"""

FTS = "create virtual table if not exists fts using fts5(text, key unindexed, seq unindexed, tokenize='trigram')"


def connect(path=None):
    path = path or config.DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(path), timeout=30, check_same_thread=False)
    db.row_factory = sqlite3.Row
    db.execute("pragma journal_mode=wal")
    db.execute("pragma synchronous=normal")
    db.executescript(SCHEMA)
    db.execute(FTS)
    return db


def meta_get(db, k, default=None):
    r = db.execute("select v from meta where k=?", (k,)).fetchone()
    return json.loads(r[0]) if r else default


def meta_set(db, k, v):
    db.execute("insert or replace into meta(k,v) values(?,?)", (k, json.dumps(v, ensure_ascii=False)))


def ro_connect(path):
    """只读打开别家 agent 的库，不写入。"""
    try:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        db.execute("select count(*) from sqlite_master").fetchone()
    except sqlite3.Error:
        db = sqlite3.connect(f"file:{path}?immutable=1", uri=True)
    db.row_factory = sqlite3.Row
    return db


def clear_session(db, key):
    """清掉会话的正文索引（摘要记录保留，用来判断要不要重写）。"""
    db.execute("delete from messages where key=?", (key,))
    db.execute("delete from files where key=?", (key,))
    db.execute("delete from fts where key=? and seq<>-2", (key,))


INDEXED_ROLES = {"user", "assistant", "doc", "note"}


def add_rows(db, key, start_seq, rows):
    """rows: [(role, ts, text)]，返回下一个 seq。"""
    seq = start_seq
    for role, ts, text in rows:
        text = (text or "")[:config.TEXT_LIMIT]
        db.execute("insert or replace into messages(key,seq,role,ts,text) values(?,?,?,?,?)",
                   (key, seq, role, ts, text))
        if role in INDEXED_ROLES and text.strip():
            db.execute("insert into fts(text,key,seq) values(?,?,?)", (text, key, seq))
        seq += 1
    return seq


def set_title_fts(db, key, title):
    db.execute("delete from fts where key=? and seq=-1", (key,))
    if title:
        db.execute("insert into fts(text,key,seq) values(?,?,-1)", (title, key))


def add_files(db, key, files):
    for path, action, ts in files:
        db.execute("insert into files(key,path,action,ts) values(?,?,?,?)", (key, path, action, ts))


SESSION_COLS = ["key", "agent", "sid", "project_id", "cwd", "title", "started", "updated",
                "n_user", "n_msgs", "resume", "archived", "sig", "state"]


def upsert_session(db, s):
    db.execute(f"insert or replace into sessions({','.join(SESSION_COLS)}) "
               f"values({','.join('?' * len(SESSION_COLS))})",
               [s.get(c) for c in SESSION_COLS])
    set_title_fts(db, s["key"], s.get("title"))
