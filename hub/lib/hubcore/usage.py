"""三家 agent 的额度（总览卡片右上角的小圆环）。全部零成本、不碰凭证：

- Claude：Claude Code 状态栏脚本（bin/statusline.py）把官方传给它的 rate_limits 写到
  ~/.agents/hub/usage/claude.json，这里只读文件。有会话回复时才更新——正好是你关心额度的时候。
- Antigravity：官方命令 `agy usage --json`（不建会话、token 全为 0）。只取 Gemini 组的 5h；
  另一组（第三方模型）用户明确不看（2026-12-13）。查询时机跟着在线会话走（用户定）：
  有 agy 在干活时每 5 分钟查一次；干完的那一刻查一次；没在干活就不查（额度不会变）。
- Codex：会话日志里本来就有 rate_limits（token_count 事件），读最新的一条。

读取 Claude 订阅凭证去调接口不合规（Anthropic 2026-02 条款：订阅凭证只能给官方产品用），不做。
"""
import glob, json, os, shutil, subprocess, threading, time
from datetime import datetime
from pathlib import Path

from . import config

CLAUDE_FILE = config.HUB_HOME / "usage" / "claude.json"
AGY_FILE = config.HUB_HOME / "usage" / "agy.json"
CODEX_SESSIONS = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "sessions"
AGY_EVERY = 300          # 干活中每 5 分钟查一次
CODEX_EVERY = 30         # Codex 日志最多 30 秒看一次
TAIL = 256 * 1024


def _iso(s):
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError):
        return None


def _win(minutes):
    if not minutes:
        return ""
    if minutes == 300:
        return "5h"
    if minutes % 1440 == 0:
        return f"{minutes // 1440} 天"
    return f"{minutes // 60}h" if minutes % 60 == 0 else f"{minutes} 分"


def agy_bin():
    return shutil.which("agy") or next((p for p in (Path.home() / ".local/bin/agy",) if p.exists()), None)


def parse_agy(d):
    """agy usage --json → Gemini 组 5h 的 {used, resets_at, window}；没有返回 None。"""
    for g in (d.get("command") or {}).get("data", {}).get("groups") or []:
        if not str(g.get("name", "")).lower().startswith("gemini"):
            continue
        bs = {b.get("window"): b for b in g.get("buckets") or [] if b.get("remaining_fraction") is not None}
        b = bs.get("5h")
        if b:
            wk = bs.get("weekly")
            return {"used": round((1 - float(b["remaining_fraction"])) * 100, 1),
                    "resets_at": _iso(b.get("reset_time")), "window": "5h",
                    "week": round((1 - float(wk["remaining_fraction"])) * 100, 1) if wk else None}
    return None


def parse_claude(d, now):
    w = (d.get("rate_limits") or {}).get("five_hour") or {}
    if w.get("used_percentage") is None:
        return None
    r = w.get("resets_at")
    try:
        r = float(r)
    except (TypeError, ValueError):
        r = _iso(r) if isinstance(r, str) else None
    wk = ((d.get("rate_limits") or {}).get("seven_day") or {}).get("used_percentage")
    out = {"used": float(w["used_percentage"]), "resets_at": r, "window": "5h", "at": d.get("at"),
           "week": float(wk) if wk is not None else None}
    if r and r <= now:                       # 窗口已重置，还没有新会话回复来更新
        out.update(used=0.0, stale=True)
    return out


def parse_codex(rl):
    cands = [w for w in (rl.get("primary"), rl.get("secondary")) if w and w.get("used_percent") is not None]
    if not cands:
        return None
    w = next((w for w in cands if w.get("window_minutes") == 300), cands[0])     # 有 5h 窗口就取它
    wk = next((x for x in cands if x is not w and x.get("window_minutes") == 10080), None)
    return {"used": float(w["used_percent"]), "resets_at": w.get("resets_at"), "window": _win(w.get("window_minutes")),
            "week": float(wk["used_percent"]) if wk else None}


class Usage:
    def __init__(self, clock=time.time, runner=None, spawn=None):
        self.clock = clock
        self.runner = runner or self._run_agy
        self.spawn = spawn or (lambda fn: threading.Thread(target=fn, daemon=True).start())
        self.agy_working = False
        self.agy_at = 0
        self.agy_busy = False
        self.codex = None
        self.codex_at = 0
        try:
            self.agy = json.loads(AGY_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.agy = None

    # ---------- Antigravity：跟着在线会话查 ----------
    def observe(self, entries, now=None):
        now = now or self.clock()
        working = any(e.get("agent") == "antigravity" and e.get("state") == "working" for e in entries)
        due = (working and now - self.agy_at >= AGY_EVERY) or (self.agy_working and not working)
        if not self.agy_at:                                    # 中台启动后先查一次
            due = True
        self.agy_working = working
        if due and not self.agy_busy:
            self.agy_at, self.agy_busy = now, True
            self.spawn(self._refresh_agy)

    def _run_agy(self):
        b = agy_bin()
        if not b:
            return None
        r = subprocess.run([str(b), "usage", "--json"], capture_output=True, text=True, timeout=30)
        return json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else None

    def _refresh_agy(self):
        try:
            d = self.runner()
            v = parse_agy(d) if d else None
            if v:
                v["at"] = self.clock()
                self.agy = v
                AGY_FILE.parent.mkdir(parents=True, exist_ok=True)
                AGY_FILE.write_text(json.dumps(v), encoding="utf-8")
        except Exception:
            pass
        finally:
            self.agy_busy = False

    # ---------- Codex：读日志 ----------
    def _codex(self, now):
        if now - self.codex_at < CODEX_EVERY:
            return self.codex
        self.codex_at = now
        try:
            days = sorted(glob.glob(str(CODEX_SESSIONS / "*" / "*" / "*")), reverse=True)[:3]
            files = sorted((f for d in days for f in glob.glob(d + "/*.jsonl")), key=os.path.getmtime, reverse=True)[:5]
            for f in files:
                with open(f, "rb") as fh:
                    fh.seek(max(0, os.path.getsize(f) - TAIL))
                    lines = fh.read().decode("utf-8", "replace").splitlines()
                for ln in reversed(lines):
                    if '"rate_limits"' not in ln:
                        continue
                    try:
                        d = json.loads(ln)
                    except ValueError:
                        continue
                    rl = (d.get("payload") or {}).get("rate_limits")
                    v = parse_codex(rl) if rl else None
                    if v:
                        v["at"] = _iso(d.get("timestamp")) or os.path.getmtime(f)
                        self.codex = v
                        return v
        except OSError:
            pass
        return self.codex

    # ---------- 对外 ----------
    def brief(self):
        now = self.clock()
        try:
            claude = parse_claude(json.loads(CLAUDE_FILE.read_text(encoding="utf-8")), now)
        except (OSError, ValueError):
            claude = None
        out = {"claude": claude, "antigravity": self.agy, "codex": self._codex(now)}
        for k, v in out.items():
            if k != "claude" and v and v.get("resets_at") and v["resets_at"] <= now:     # 窗口已重置
                out[k] = dict(v, used=0.0, stale=True)
        return out
