"""会话摘要：会话闲下来以后，用 Vertex 的 gemini-3.1-flash-lite 写一份「主题 + 要点 + 决定 + 产出 + 待办」。

- 写到哪：正式项目 → 项目根/.hub/sessions/<agent>-<编号>.md（项目即文件夹，agent 清掉原始记录也还在）；
  待确认项目和其他归类 → ~/.agents/hub/summaries/（不往没收入的文件夹里写东西）；
  macOS 受保护位置（桌面、文稿等）里的项目同样放 ~/.agents/hub/summaries/。
- 什么时候写：会话最后一次更新已超过 IDLE_MINUTES（默认 2 小时），或 Claude 会话结束钩子点名（只限还没写过的）。
  写过之后：续聊又多了 RESUMMARY_MSGS（6）条以上消息、并再次闲置满 2 小时，才自动重写一次；少于这个数只标
  「会话之后有更新」，要重写由用户点「重写摘要」。结束钩子不触发重写。
  内容太少（不足 20 字）只记空记录、不调模型，等消息数变化再试。
- 发出去的只有：用户说的话、agent 的回答、改过的文件路径。不发工具输出、思考过程。
- 开关：项目 .hub/project.json 里 "summaries": false 即关闭；其他归类在 ~/.agents/hub/settings.json 的
  "summaries_off" 里。
- 用量（只有 token 数）记在 ~/.agents/hub/summary_usage.jsonl。
"""
import datetime
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import config
from . import projects as hp

MODEL = os.environ.get("HUB_SUMMARY_MODEL", "gemini-3.1-flash-lite")
IDLE_MINUTES = int(os.environ.get("HUB_SUMMARY_IDLE", "120"))   # 只写一次，多等一会儿，免得截在半路
RESUMMARY_MSGS = int(os.environ.get("HUB_RESUMMARY_MSGS", "6"))   # 续聊多了这么多条消息才自动重写
MAX_CHARS = 80_000          # 发给模型的正文上限（头尾各取一半）
MSG_CHARS = 4_000           # 单条消息上限
SUMMARY_DIR = config.HUB_HOME / "summaries"
USAGE_LOG = config.HUB_HOME / "summary_usage.jsonl"

SYSTEM = """你是项目助理，为一次人与 AI 助手的工作会话写存档摘要，供以后检索和回顾。
只根据给出的对话写，不编造；对话里没有的项留空数组。中文，简洁，用名词短语和短句，不写客套话。
title：12–20 字，说清这次会话做了什么（不要以"关于""讨论"开头）。
topic：一句话（40 字以内）的主题。
points：3–6 条要点：做了什么、得出什么结论。
decisions：用户明确拍板或否决的事项（写明"定了…"或"否决了…"）。
outputs：产出或改动的主要文件和成果（用文件名或简短描述）。
todo：会话结束时仍待办或待用户决定的事。"""

SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "title": {"type": "STRING"},
        "topic": {"type": "STRING"},
        "points": {"type": "ARRAY", "items": {"type": "STRING"}},
        "decisions": {"type": "ARRAY", "items": {"type": "STRING"}},
        "outputs": {"type": "ARRAY", "items": {"type": "STRING"}},
        "todo": {"type": "ARRAY", "items": {"type": "STRING"}},
    },
    "required": ["title", "topic", "points", "decisions", "outputs", "todo"],
}

AGENT_NAMES = {"claude": "Claude Code", "codex": "Codex", "antigravity": "Antigravity"}


# ---------- 模型（可插拔：config.json 的 summary 一节） ----------
# 摘要只走 API 密钥计费或自己的插件，不用任何 agent 的订阅登录：这是中台程序自己的取舍——它不替用户在后台花订阅额度
# （订阅按个人使用设计，第三方程序不应拿订阅凭据替用户发请求）。用户和 agent 按需运行 claude -p 等，以各家条款为准。没配置 = 关闭，后台一次模型都不调。
#   {"summary": {"provider": "anthropic" | "gemini" | "openai" | "plugin" | "off",
#                "model": "…", "api_key_file": "~/.agents/hub/keys/xxx.key"（或 "api_key_env": "XXX_API_KEY"），
#                "base_url": "…"（openai 兼容接口可改）, "plugin": "~/路径/插件.py"（plugin 用）}}
# 插件：一个 .py 文件，提供 call(prompt, system, schema) -> (dict, usage)。
DEFAULT_MODEL = {"anthropic": "claude-opus-5-5", "gemini": "gemini-3.1-flash-lite"}   # openai 兼容接口各家模型名不同：必须在配置里写 model


def summary_cfg():
    try:
        c = json.loads((config.HUB_HOME / "config.json").read_text(encoding="utf-8")).get("summary") or {}
    except (OSError, ValueError, AttributeError):
        c = {}
    prov = str(c.get("provider") or "off").lower()
    return {**c, "provider": prov, "model": c.get("model") or DEFAULT_MODEL.get(prov) or ""}


def enabled():
    return summary_cfg()["provider"] != "off"


def _key(c):
    if c.get("api_key_file"):
        return Path(os.path.expanduser(c["api_key_file"])).read_text(encoding="utf-8").strip()
    if c.get("api_key_env") and os.environ.get(c["api_key_env"]):
        return os.environ[c["api_key_env"]]
    raise RuntimeError("摘要没配密钥（config.json 的 summary.api_key_file 或 api_key_env）")


def _json_from(text):
    text = text.strip()
    if text.startswith("```"):
        text = text.strip("`").split("\n", 1)[-1]
    i, j = text.find("{"), text.rfind("}")
    return json.loads(text[i:j + 1])


def _post(url, body, headers):
    last = None
    for attempt in range(3):
        req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={**headers, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}"
            if e.code not in (429, 500, 503, 529):
                break
        except (urllib.error.URLError, TimeoutError, ValueError) as e:
            last = type(e).__name__
        time.sleep(5 * (attempt + 1))
    raise RuntimeError(last or "unknown")


JSON_HINT = "\n只输出一个 JSON 对象，字段：title、topic（字符串），points、decisions、outputs、todo（字符串数组）。"


# 标准 JSON Schema（Anthropic 结构化输出用；Gemini 那份是它自己的写法）
JSON_SCHEMA = {"type": "object", "additionalProperties": False, "required": SCHEMA["required"],
               "properties": {k: ({"type": "string"} if v["type"] == "STRING" else {"type": "array", "items": {"type": "string"}})
                              for k, v in SCHEMA["properties"].items()}}
FALLBACK_MODELS = {"claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5"}


def _anthropic(prompt, c):
    """Anthropic：用官方 SDK（选了这一项才需要 pip install anthropic；中台本身仍零依赖）。
    密钥：config 里的 api_key_file / api_key_env；都没有就交给 SDK 自己找（ANTHROPIC_API_KEY 或 ant auth login 的登录）。"""
    try:
        import anthropic
    except ImportError:
        raise RuntimeError("摘要选了 anthropic，但没装官方 SDK：python3 -m pip install anthropic")
    try:
        key = _key(c)
    except RuntimeError:
        key = None
    client = anthropic.Anthropic(api_key=key) if key else anthropic.Anthropic()
    model = c["model"]
    req = dict(model=model, max_tokens=16000, system=SYSTEM, messages=[{"role": "user", "content": prompt}],
               output_config={"effort": str(c.get("effort") or "low"),          # 摘要是简单任务：low 够用；可在配置里改
                              "format": {"type": "json_schema", "schema": JSON_SCHEMA}})
    if model in FALLBACK_MODELS:      # 这些模型被安全分类器拒答时，服务端自动换模型重跑（默认路由）
        resp = client.beta.messages.create(betas=["server-side-fallback-2026-07-01"], fallbacks="default", **req)
    else:
        resp = client.messages.create(**req)
    if resp.stop_reason == "refusal":
        cat = getattr(getattr(resp, "stop_details", None), "category", None)
        raise RuntimeError(f"模型拒绝写这段摘要（{cat or '原因未说明'}）")
    text = next((b.text for b in resp.content if b.type == "text"), "")
    usage = resp.usage.model_dump() if hasattr(resp.usage, "model_dump") else {}
    return json.loads(text), usage


def provider_call(prompt):
    """按 config.json 调模型，返回 (dict, usage)。"""
    c = summary_cfg()
    prov, model = c["provider"], c["model"]
    if prov == "off":
        raise RuntimeError("摘要没配置（config.json 的 summary.provider），现在是关闭的")
    if prov == "plugin":
        import importlib.util
        path = os.path.expanduser(str(c.get("plugin") or ""))
        spec = importlib.util.spec_from_file_location("hub_summary_plugin", path)
        if not spec or not spec.loader:
            raise RuntimeError(f"找不到摘要插件：{path}")
        mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
        return mod.call(prompt, SYSTEM, SCHEMA)
    if prov == "gemini":
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        body = {"systemInstruction": {"parts": [{"text": SYSTEM}]}, "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {"responseMimeType": "application/json", "responseSchema": SCHEMA, "maxOutputTokens": 2048}}
        resp = _post(url, body, {"x-goog-api-key": _key(c)})
        return json.loads(resp["candidates"][0]["content"]["parts"][0]["text"]), resp.get("usageMetadata") or {}
    if prov == "anthropic":
        return _anthropic(prompt, c)
    if prov == "openai":
        if not c.get("model"):
            raise RuntimeError("openai 兼容接口要在 config.json 的 summary.model 写模型名")
        base = str(c.get("base_url") or "https://api.openai.com/v1").rstrip("/")
        resp = _post(base + "/chat/completions",
                     {"model": model, "response_format": {"type": "json_object"},
                      "messages": [{"role": "system", "content": SYSTEM + JSON_HINT}, {"role": "user", "content": prompt}]},
                     {"Authorization": "Bearer " + _key(c)})
        return _json_from(resp["choices"][0]["message"]["content"]), resp.get("usage") or {}
    raise RuntimeError(f"不认识的摘要提供方：{prov}")


# ---------- 选哪些会话 ----------

def _parse_iso(s):
    try:
        return datetime.datetime.fromisoformat(s)
    except (TypeError, ValueError):
        return None


def target(db, key):
    """摘要写到哪：(路径, 是否允许)。"""
    s = db.execute("select s.agent, s.sid, s.project_id, p.kind, p.root from sessions s "
                   "left join projects p on p.id=s.project_id where s.key=?", (key,)).fetchone()
    if not s:
        return None, False
    name = f"{s['agent']}-{s['sid']}.md"
    if s["kind"] == "project" and s["root"] and not hp.is_protected(s["root"]) and os.path.isdir(s["root"]):
        pj = hp.read_project_json(s["root"]) or {}
        return Path(s["root"]) / ".hub" / "sessions" / name, pj.get("summaries", True) is not False
    off = set(hp.load_settings().get("summaries_off", []))
    sub = re.sub(r"[^\w.-]+", "_", s["project_id"] or "misc")[:120]
    return SUMMARY_DIR / sub / name, (s["project_id"] or "") not in off


def read_front(path):
    try:
        with open(path, encoding="utf-8") as f:
            first = f.readline()
    except OSError:
        return None
    m = re.match(r"<!--hub (.*?)-->", first)
    try:
        return json.loads(m.group(1)) if m else None
    except ValueError:
        return None


def due(db, now=None, force_keys=()):
    """该自动写摘要的会话 key，最新的在前。写过的只在续聊又多了 RESUMMARY_MSGS 条以上消息、
    并再次闲置满 IDLE_MINUTES 后重写一次（其余要重写由用户点「重写摘要」或 hub summarize --key）。
    force_keys：会话结束钩子点名的，不等闲置；只对还没有摘要的会话有效。"""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    idle = datetime.timedelta(minutes=IDLE_MINUTES)
    out = []
    for r in db.execute("select key, updated, n_msgs from sessions where title is not null "
                        "order by updated desc nulls last").fetchall():
        st = db.execute("select n_msgs, data from summaries where key=?", (r["key"],)).fetchone()
        u = _parse_iso(r["updated"])
        if st and st["data"] is not None:       # 已经写过：续聊够多、又闲下来了才重写
            if (r["n_msgs"] or 0) - (st["n_msgs"] or 0) < RESUMMARY_MSGS or not u or now - u < idle:
                continue
            path, allowed = target(db, r["key"])
            if allowed and path is not None:
                out.append(r["key"])
            continue
        if st and (st["n_msgs"] or 0) == (r["n_msgs"] or 0):
            continue        # 上次内容太少只记了空记录，之后也没新内容
        if r["key"] not in force_keys:
            if u and now - u < idle:
                continue        # 还在进行中
        path, allowed = target(db, r["key"])
        if not allowed or path is None:
            continue
        if not st:          # 索引重建过：文件里已有摘要就认回，不重写
            fr = read_front(path)
            if fr and fr.get("data"):
                _store(db, r["key"], fr, path, fr.get("data"))
                continue
        out.append(r["key"])
    return out


# ---------- 拼输入 ----------

def build_prompt(db, key):
    s = db.execute("select s.*, p.name pname from sessions s left join projects p on p.id=s.project_id "
                   "where s.key=?", (key,)).fetchone()
    parts = []
    for m in db.execute("select role, text from messages where key=? and role in ('user','assistant','doc','note') "
                        "order by seq", (key,)):
        t = (m["text"] or "").strip()
        if not t:
            continue
        if len(t) > MSG_CHARS:
            t = t[:MSG_CHARS // 2] + "\n…（中间省略）…\n" + t[-MSG_CHARS // 2:]
        tag = {"user": "【用户】", "assistant": "【助手】", "doc": "【文档】", "note": "【记录】"}[m["role"]]
        parts.append(tag + t)
    body = "\n\n".join(parts)
    if len(body) > MAX_CHARS:
        body = body[:MAX_CHARS // 2] + "\n\n…（会话很长，中间省略）…\n\n" + body[-MAX_CHARS // 2:]
    files = [r[0] for r in db.execute("select distinct path from files where key=? limit 60", (key,))]
    head = (f"项目：{s['pname'] or ''}\n工具：{AGENT_NAMES.get(s['agent'], s['agent'])}\n"
            f"原标题：{s['title'] or ''}\n时间：{s['started'] or ''} → {s['updated'] or ''}\n")
    if files:
        head += "改过的文件：\n" + "\n".join("- " + f for f in files) + "\n"
    return head + "\n对话：\n\n" + body, len(body)


# ---------- 写出 ----------

def render_md(s, data, meta):
    front = dict(meta, data=data)
    lines = [f"<!--hub {json.dumps(front, ensure_ascii=False)}-->", f"# {data.get('title') or s['title']}", "",
             f"- 工具：{AGENT_NAMES.get(s['agent'], s['agent'])}　会话：`{s['sid']}`",
             f"- 时间：{s['started'] or ''} → {s['updated'] or ''}",
             f"- 原标题：{s['title'] or ''}", "", f"**主题**：{data.get('topic', '')}", ""]
    for k, h in (("points", "要点"), ("decisions", "决定"), ("outputs", "产出"), ("todo", "待办")):
        items = [x for x in data.get(k) or [] if str(x).strip()]
        if items:
            lines += [f"## {h}", *[f"- {x}" for x in items], ""]
    lines += ["---", f"由 {meta['model']} 于 {meta['at']} 自动生成，可能有误；以原会话为准。", ""]
    return "\n".join(lines)


def _store(db, key, meta, path, data):
    db.execute("insert or replace into summaries(key, updated, n_msgs, at, model, path, data) values(?,?,?,?,?,?,?)",
               (key, meta.get("updated"), meta.get("n_msgs"), meta.get("at"), meta.get("model"), str(path),
                json.dumps(data, ensure_ascii=False) if data is not None else None))
    db.execute("delete from fts where key=? and seq=-2", (key,))
    if data:
        text = "\n".join([data.get("title", ""), data.get("topic", "")] +
                         [str(x) for k in ("points", "decisions", "outputs", "todo") for x in data.get(k) or []])
        db.execute("insert into fts(text,key,seq) values(?,?,-2)", (text, key))


class _NoLock:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def summarize_one(db, key, call=None, lock=None):
    """call(prompt) -> (dict, usage)。lock：在服务里调用时，读写索引持锁，调模型时不持锁。"""
    call = call or provider_call
    ctx = lock or _NoLock()
    with ctx:
        s = dict(db.execute("select * from sessions where key=?", (key,)).fetchone())
        prompt, n_chars = build_prompt(db, key)
        path, allowed = target(db, key)
    if not allowed or path is None:
        return None
    meta = {"key": key, "updated": s["updated"], "n_msgs": s["n_msgs"], "model": summary_cfg()["model"] if call is provider_call else "test", "at": hp.now_iso()}
    if n_chars < 20:        # 几乎没内容：记一笔，不调模型
        with ctx:
            _store(db, key, meta, path, None)
            db.commit()
        return {"key": key, "skipped": "empty"}
    t0 = time.time()
    data, usage = call(prompt)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(render_md(s, data, meta), encoding="utf-8")
    tmp.replace(path)
    with ctx:
        _store(db, key, meta, path, data)
        db.commit()
    rec = {"at": meta["at"], "key": key, "chars": n_chars, "seconds": round(time.time() - t0, 1),
           "prompt_tokens": usage.get("promptTokenCount"), "output_tokens": usage.get("candidatesTokenCount"),
           "thought_tokens": usage.get("thoughtsTokenCount")}
    USAGE_LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(USAGE_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")
    return rec


def set_switch(db, pid, on):
    """开关某个项目（或归类）的摘要。"""
    p = db.execute("select kind, root from projects where id=?", (pid,)).fetchone()
    if not p:
        raise ValueError("没有这个项目")
    if p["kind"] == "project" and p["root"] and not hp.is_protected(p["root"]):
        data = hp.read_project_json(p["root"]) or hp.ensure_project_json(p["root"])
        data["summaries"] = bool(on)
        hp.write_project_json(p["root"], data)
    else:
        s = hp.load_settings()
        off = set(s.get("summaries_off", []))
        (off.discard if on else off.add)(pid)
        s["summaries_off"] = sorted(off)
        hp.save_settings(s)


def switch_state(db, pid):
    p = db.execute("select kind, root from projects where id=?", (pid,)).fetchone()
    if not p:
        return None
    if p["kind"] == "project" and p["root"] and not hp.is_protected(p["root"]):
        return (hp.read_project_json(p["root"]) or {}).get("summaries", True) is not False
    return pid not in set(hp.load_settings().get("summaries_off", []))
