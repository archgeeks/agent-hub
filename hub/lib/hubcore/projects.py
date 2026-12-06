"""会话工作目录 → 项目。

规则（启用即登记）：
1. 在 ~/.agents、~/.claude、~/.codex、~/.gemini 下 → 「技能与配置」
2. 在临时目录下 → 「临时目录」
3. 从工作目录往上找，最近一个有 AGENTS.md 或 .hub/project.json 的文件夹就是项目根；
   有 AGENTS.md 而没有 .hub/project.json 的，当场写一份（登记入册，给一个固定编号）。
4. 找不到：~/Projects 下取第一级文件夹，其他地方取 git 根或工作目录本身 → 「待确认项目」，
   用户在中台点「收入」后才写 .hub/project.json。
5. 工作目录已不存在（项目改名或搬走）：按历史路径表找回原项目。
"""
import datetime
import json
import os
import uuid
from pathlib import Path

from . import config

BUCKETS = {
    "bucket:config": "技能与配置",
    "bucket:tmp": "临时目录",
    "bucket:misc": "其他",
    "bucket:removed": "已删除的项目",
}


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def _under(p, base):
    p, base = str(p), str(base).rstrip("/")
    return p == base or p.startswith(base + "/")


def is_protected(p):
    return any(_under(p, d) for d in config.PROTECTED_DIRS)


def read_project_json(root):
    f = Path(root) / ".hub" / "project.json"
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def write_project_json(root, data):
    d = Path(root) / ".hub"
    d.mkdir(exist_ok=True)
    tmp = d / "project.json.tmp"
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(d / "project.json")


def ensure_project_json(root):
    """登记：没有就建，有就补上当前路径。返回 project.json 内容。"""
    root = str(root)
    data = read_project_json(root)
    changed = False
    if not data or not data.get("id"):
        data = {"id": uuid.uuid4().hex[:12], "name": os.path.basename(root),
                "created": now_iso(), "paths": [root]}
        changed = True
    paths = data.setdefault("paths", [])
    if root not in paths:
        paths.append(root)
        changed = True
    if changed:
        write_project_json(root, data)
    return data


def load_settings():
    try:
        return json.loads(config.SETTINGS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_settings(s):
    config.SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.SETTINGS_PATH.write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")


class Resolver:
    def __init__(self, db):
        self.db = db
        self.cache = {}
        self.seen = {}          # id -> dict(root,name,kind,created)
        st = load_settings()
        self.ignored = set(st.get("ignored", []))
        self.removed = set((st.get("removed_projects") or {}).keys())     # 用户在中台移除的项目：会话归「已删除的项目」
        if self.removed:
            self._bucket("bucket:removed")      # 没有会话也列出来：撤销移除从这里进
        self.old_paths = {r["path"]: r["project_id"] for r in db.execute("select path, project_id from project_paths")}
        self._quick()       # 随手问总在，哪怕还没有会话
        for root in st.get("made_projects", []):     # 在中台新建的项目：还没有会话也列出来
            pj = os.path.isdir(root) and not is_protected(root) and read_project_json(root)
            if pj and pj.get("id") not in self.removed:
                self._project(root)

    def _quick(self):
        self.seen["quick"] = {"root": str(config.QUICK_DIR), "name": "随手问", "kind": "quick", "created": None}
        return "quick"

    def _bucket(self, bid):
        self.seen.setdefault(bid, {"root": None, "name": BUCKETS[bid], "kind": "bucket", "created": None})
        return bid

    def _project(self, root):
        data = ensure_project_json(root)
        pid = data["id"]
        self.seen[pid] = {"root": str(root), "name": data.get("name") or os.path.basename(str(root)),
                          "kind": "project", "created": data.get("created")}
        for p in data.get("paths", []) + [str(root)]:
            if self.old_paths.get(p) != pid:
                self.old_paths[p] = pid
                self.db.execute("insert or replace into project_paths(path,project_id) values(?,?)", (p, pid))
        return pid

    def _pending(self, root):
        root = str(root)
        if root in self.ignored:
            return self._bucket("bucket:misc")
        pid = "pending:" + root
        self.seen[pid] = {"root": root, "name": os.path.basename(root) or root, "kind": "pending", "created": None}
        return pid

    def resolve(self, cwd):
        if cwd in self.cache:
            return self.cache[cwd]
        pid = self._resolve(cwd)
        if pid in self.removed:
            self.seen.pop(pid, None)
            pid = self._bucket("bucket:removed")
        self.cache[cwd] = pid
        return pid

    def _resolve(self, cwd):
        if not cwd:
            return self._bucket("bucket:misc")
        p = os.path.normpath(cwd)
        home = str(config.HOME)
        if any(_under(p, d) for d in config.CONFIG_DIRS):
            return self._bucket("bucket:config")
        if any(_under(p, d) for d in config.TMP_DIRS):
            return self._bucket("bucket:tmp")
        if _under(p, config.QUICK_DIR):
            return self._quick()
        if p == home or p == "/":
            return self._bucket("bucket:misc")

        # 受保护位置：不碰文件，只看历史路径表
        if any(_under(p, d) for d in config.PROTECTED_DIRS):
            best = self._known(p)
            return self._moved(best) if best else self._pending(p)

        # 工作目录不在了：按历史路径找回
        if not os.path.exists(p):
            best = None
            for old, opid in self.old_paths.items():
                if _under(p, old) and (best is None or len(old) > len(best[0])):
                    best = (old, opid)
            if best:
                return self._moved(best[1])

        git_root = None
        d = p
        while d and d != home and d != "/":
            if os.path.isfile(os.path.join(d, "AGENTS.md")) or os.path.isfile(os.path.join(d, ".hub", "project.json")):
                return self._project(d)
            if git_root is None and os.path.exists(os.path.join(d, ".git")):
                git_root = d
            d = os.path.dirname(d)

        if _under(p, config.PROJECTS_ROOT) and p != str(config.PROJECTS_ROOT):
            rel = os.path.relpath(p, config.PROJECTS_ROOT).split(os.sep)[0]
            return self._pending(os.path.join(str(config.PROJECTS_ROOT), rel))
        return self._pending(git_root or p)

    def _known(self, p):
        best = None
        for old, opid in self.old_paths.items():
            if _under(p, old) and (best is None or len(old) > len(best[0])):
                best = (old, opid)
        return best[1] if best else None

    def _moved(self, pid):
        """项目搬走了：用它现在的位置（若这次扫描见过）或最后已知位置。"""
        if pid in self.seen:
            return pid
        row = self.db.execute("select root,name,created from projects where id=?", (pid,)).fetchone()
        protected = row and row["root"] and any(_under(row["root"], d) for d in config.PROTECTED_DIRS)
        if row and row["root"] and not protected and os.path.exists(row["root"]):
            return self._project(row["root"])
        self.seen[pid] = {"root": row["root"] if row else None,
                          "name": row["name"] if row else next(          # 刚撤销移除、索引里没有它：用历史路径的文件夹名
                              (os.path.basename(p) for p, i in self.old_paths.items() if i == pid), pid),
                          "kind": "project", "created": row["created"] if row else None}
        return pid


def confirm_pending(root):
    """用户点「收入」：写 .hub/project.json，之后按正式项目处理。"""
    if not os.path.isdir(root):
        raise ValueError("文件夹不存在")
    return ensure_project_json(root)


def ignore_pending(root):
    s = load_settings()
    ig = set(s.get("ignored", []))
    ig.add(root)
    s["ignored"] = sorted(ig)
    save_settings(s)


def status_section(root):
    """读项目 AGENTS.md 里「当前状态」一节，原文返回。"""
    if not root or is_protected(root):
        return None
    f = Path(root) / "AGENTS.md"
    try:
        lines = f.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    out, on = [], False
    for ln in lines:
        if ln.startswith("## "):
            if on:
                break
            on = "当前状态" in ln or "状态与待办" in ln
            if on:
                out.append(ln)
            continue
        if on:
            out.append(ln)
    return "\n".join(out).strip() or None


# ---------- 从中台移除（2026-12-05 用户定：只动中台登记，会话不删、归「已删除的项目」，可撤销） ----------

def remove_project(pid, name, root):
    s = load_settings()
    rp = s.setdefault("removed_projects", {})
    rp[pid] = {"name": name, "root": root, "at": now_iso()}
    s["made_projects"] = [r for r in s.get("made_projects", []) if r != root]
    save_settings(s)


def restore_project(pid):
    s = load_settings()
    rec = (s.get("removed_projects") or {}).pop(pid, None)
    save_settings(s)
    return rec


def removed_projects():
    return load_settings().get("removed_projects") or {}
