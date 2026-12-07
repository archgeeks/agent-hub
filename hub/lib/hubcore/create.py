"""在中台里新建项目、往项目里上传文件（2026-12-04 用户定，按助手方案）。

- 新建 = 建文件夹 + 简短 AGENTS.md（背景一句话、状态待办、文档索引）+ input/ + .hub/project.json；
  记进 settings.json 的 made_projects，还没有会话也出现在中台。
- 位置：远程只能从白名单父目录里选（~/Projects + 现有正式项目所在的父目录）；本机还可以在访达里选任意目录。
  都不能在受保护位置（桌面、文稿、下载、资源库）、配置目录、临时目录、随手问里，也不能套在别的项目里面。
- 上传：分块（每块 ≤ 1MB），放 input/<日期>/（如 input/20261207）；同名不覆盖，自动加「 (2)」；单个文件上限 UPLOAD_MAX。
"""
import os
import re
import subprocess
import time
from pathlib import Path

from . import config
from . import projects as hp

UPLOAD_MAX = 100 * 1024 * 1024
CHUNK_MAX = 1024 * 1024
INPUT_DIR = "input"
_BAD = re.compile(r'[\x00-\x1f\x7f/\\:]')


class Refuse(ValueError):
    """给用户看的拒绝理由。"""


def _home():
    return str(config.HOME)


def _blocked(p):
    """不能在这里建项目的理由；可以则返回 None。"""
    p = os.path.normpath(p)
    if not hp._under(p, _home()) or p == _home():
        return "只能建在个人目录下的文件夹里"
    if hp.is_protected(p):
        return "桌面、文稿、下载、资源库里中台不碰文件"
    for d in list(config.CONFIG_DIRS) + list(config.TMP_DIRS) + [config.HUB_HOME]:
        if hp._under(p, d):
            return "这是 agent 配置或临时目录"
    if hp._under(p, config.QUICK_DIR):
        return "随手问的文件夹里不建项目"
    d = os.path.dirname(p)
    while d and d not in (_home(), "/"):            # 不套在别的项目里
        if os.path.isfile(os.path.join(d, "AGENTS.md")) or os.path.isfile(os.path.join(d, ".hub", "project.json")):
            return f"在项目「{os.path.basename(d)}」里面"
        d = os.path.dirname(d)
    return None


def parents(db):
    """可选的父目录：~/Projects 在前，然后是现有正式项目所在的父目录（按项目多少排）。"""
    count = {}
    for r in db.execute("select root from projects where kind='project' and root is not null"):
        d = os.path.dirname(r["root"])
        count[d] = count.get(d, 0) + 1
    pr = str(config.PROJECTS_ROOT)
    res = []
    for d in [pr] + sorted((d for d in count if d != pr), key=lambda d: -count[d]):
        if d in res or d == _home() or _blocked(os.path.join(d, "x")) or (d != pr and not os.path.isdir(d)):
            continue
        res.append(d)
    return [{"path": d, "label": "~" + d[len(_home()):] if d.startswith(_home() + "/") else d} for d in res]


def clean_name(name, what="项目名"):
    n = _BAD.sub("", str(name or "")).strip().strip(".").strip()
    if not n:
        raise Refuse(f"{what}是空的")
    if len(n) > 80:
        raise Refuse(f"{what}太长（最多 80 字）")
    return n


AGENTS_TMPL = """# {name}

## 背景
{desc}

## 已定事项
- （还没有）

## 当前状态与待办
- {today} 在数智中台新建项目。输入文件放 `input/`。

## 文档索引
- `input/`：用户提供的输入文件（中台上传默认放这里）

## 进展
- {today}：建项目。
"""


def new_project(db, parent, name, desc="", remote=False):
    """返回新项目的 (根目录, 编号)。"""
    name = clean_name(name)
    parent = os.path.normpath(os.path.expanduser(str(parent or config.PROJECTS_ROOT)))
    if remote and parent not in [p["path"] for p in parents(db)]:
        raise Refuse("远程只能建在列出的位置里")
    root = os.path.join(parent, name)
    why = _blocked(root)
    if why:
        raise Refuse(why)
    if os.path.exists(root):
        raise Refuse("这个位置已经有同名文件夹")
    if not os.path.isdir(parent):
        if parent != str(config.PROJECTS_ROOT):
            raise Refuse("父目录不存在")
        os.makedirs(parent)
    os.mkdir(root)
    os.mkdir(os.path.join(root, INPUT_DIR))
    desc = " ".join(str(desc or "").split())[:500] or "（待补：这个项目要做什么、给谁、什么时候要）"
    Path(root, "AGENTS.md").write_text(AGENTS_TMPL.format(name=name, desc=desc, today=time.strftime("%Y-%m-%d")), encoding="utf-8")
    data = hp.ensure_project_json(root)
    s = hp.load_settings()
    s["made_projects"] = [r for r in s.get("made_projects", []) if r != root] + [root]
    hp.save_settings(s)
    return root, data["id"]


def pick_folder():
    """本机：弹访达选文件夹（在 Mac 屏幕上，远程不给）。取消返回 None。"""
    r = subprocess.run(["osascript", "-e", 'POSIX path of (choose folder with prompt "新项目建在哪个文件夹里")'],
                       capture_output=True, text=True, timeout=600)
    p = r.stdout.strip().rstrip("/")
    return p or None


# ---------- 上传 ----------

def _free_name(d, name):
    stem, ext = os.path.splitext(name)
    cand, i = name, 2
    while os.path.exists(os.path.join(d, cand)):
        cand, i = f"{stem} ({i}){ext}", i + 1
    return cand


def dated_input(day=None):
    """上传放 input/<日期>（如 input/20261207，2026-12-07 用户定）。day 由页面给（一批文件跨了午夜也放同一个文件夹），
    不合格式就用今天。"""
    day = str(day or "")
    if not re.fullmatch(r"20\d{6}", day):
        day = time.strftime("%Y%m%d")
    return f"{INPUT_DIR}/{day}"


def upload(root, name, up, off, total, data, sub=INPUT_DIR):
    """收一块。up 是这次上传的编号（页面生成）；最后一块到齐后改成正式文件名。返回 {done, got, rel?}。"""
    name = clean_name(os.path.basename(str(name or "")), "文件名")
    if not re.fullmatch(r"[A-Za-z0-9]{6,40}", str(up or "")):
        raise Refuse("上传编号不对")
    if total < 0 or total > UPLOAD_MAX:
        raise Refuse(f"单个文件最多 {UPLOAD_MAX // 1024 // 1024}MB")
    if len(data) > CHUNK_MAX or off < 0 or off + len(data) > total:
        raise Refuse("分块不对")
    d = os.path.join(root, sub)
    os.makedirs(d, exist_ok=True)
    part = os.path.join(d, f".{up}.part")
    have = os.path.getsize(part) if os.path.exists(part) else 0
    if off == 0 and have:
        os.remove(part)
        have = 0
    if off != have:
        raise Refuse(f"分块顺序不对（已有 {have}，来的是 {off}）")
    with open(part, "ab") as f:
        f.write(data)
    got = off + len(data)
    if got < total:
        return {"done": False, "got": got}
    final = _free_name(d, name)
    os.replace(part, os.path.join(d, final))
    return {"done": True, "got": got, "rel": f"{sub}/{final}"}


def clean_parts(root, days=1):
    """没传完丢下的 .part：一天后删（input/ 和下面的日期文件夹）。"""
    base = os.path.join(root, INPUT_DIR)
    cut = time.time() - days * 86400
    try:
        dirs = [base] + [os.path.join(base, x) for x in os.listdir(base) if os.path.isdir(os.path.join(base, x))]
    except OSError:
        return
    for d in dirs:
        try:
            for f in os.listdir(d):
                p = os.path.join(d, f)
                if f.startswith(".") and f.endswith(".part") and os.path.getmtime(p) < cut:
                    os.remove(p)
        except OSError:
            pass


# ---------- 移除项目（2026-12-05 用户定） ----------
# 只动中台登记；会话记录是各家 agent 的，不删（归「已删除的项目」，可撤销）。
# 可选「同时把项目文件夹移到废纸篓」：只在本机，要输入项目名确认；用系统的 /usr/bin/trash，能从废纸篓找回。

def folder_stats(root, limit=200000):
    n = size = 0
    for d, dirs, files in os.walk(root):
        for f in files:
            try:
                size += os.lstat(os.path.join(d, f)).st_size
            except OSError:
                pass
            n += 1
            if n >= limit:
                return {"files": n, "bytes": size, "more": True}
    return {"files": n, "bytes": size, "more": False}


def trash_refuse(root):
    """不能整个扔进废纸篓的理由；可以则 None。"""
    r = os.path.normpath(root or "")
    if not r or not os.path.isdir(r):
        return "文件夹已经不在"
    if os.path.islink(r):
        return "这是个链接，不动它"
    home = _home()
    if not hp._under(r, home) or r == home or hp.is_protected(r):
        return "这个位置中台不碰文件"
    keep = [str(config.PROJECTS_ROOT), str(config.QUICK_DIR), os.path.join(home, ".agents"), str(config.HUB_HOME)]
    keep += [str(d) for d in config.CONFIG_DIRS]
    if any(hp._under(k, r) for k in keep):        # 是这些位置本身或它们的上级
        return "这个文件夹里有中台、技能或 agent 配置，不能整个删"
    return None


def trash(root):
    why = trash_refuse(root)
    if why:
        raise Refuse(why)
    r = subprocess.run(["/usr/bin/trash", root], capture_output=True, text=True, timeout=120)
    if r.returncode != 0 or os.path.exists(root):
        raise Refuse("移到废纸篓没成功：" + (r.stderr.strip()[:120] or f"退出码 {r.returncode}"))
