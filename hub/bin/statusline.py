#!/usr/bin/env python3
"""Claude Code 状态栏：终端底部一行——额度（5h / 周 / 上下文）+ 模型与思考档；并把额度写给中台。

Claude Code 每次刷新状态栏都会把会话信息（JSON）从 stdin 传进来，其中 rate_limits
是官方字段（v2.1.80 起，仅 Pro/Max 订阅）。这里只读这份输入，不调模型、不碰任何凭证。
中台读 ~/.agents/hub/usage/claude.json 显示总览卡片上的 5h 圆环。

配置（~/.claude/settings.json）：
  "statusLine": {"type": "command", "command": "python3 ~/.agents/skills/studio-hub/bin/statusline.py"}
"""
import json, os, sys, time

OUT = os.path.expanduser("~/.agents/hub/usage/claude.json")


def pct(w):
    try:
        return float(w["used_percentage"])
    except (KeyError, TypeError, ValueError):
        return None


def hm(ts):
    try:
        return time.strftime("%H:%M", time.localtime(float(ts)))
    except (TypeError, ValueError):
        return ""


def main():
    try:
        d = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        d = {}
    rl = d.get("rate_limits") or {}
    if rl:
        try:
            os.makedirs(os.path.dirname(OUT), exist_ok=True)
            tmp = OUT + ".tmp"
            with open(tmp, "w") as f:
                json.dump({"at": time.time(), "rate_limits": rl}, f)
            os.replace(tmp, OUT)
        except OSError:
            pass
    # 一行（用户嫌多行丑）：模型 + 思考档在前，额度接在后面（用户定 2026-12-13）
    quota = []
    five, week = rl.get("five_hour") or {}, rl.get("seven_day") or {}
    p = pct(five)
    if p is not None:
        r = hm(five.get("resets_at"))
        quota.append(f"5h {p:.0f}%" + (f"（{r} 重置）" if r else ""))
    p = pct(week)
    if p is not None:
        quota.append(f"周 {p:.0f}%")
    p = pct(d.get("context_window") or {})
    if p is not None:
        quota.append(f"上下文 {p:.0f}%")
    model = [x for x in ((d.get("model") or {}).get("display_name"), (d.get("effort") or {}).get("level"),
                         "fast" if d.get("fast_mode") else None) if x]
    print(" · ".join(([" ".join(model)] if model else []) + quota))


if __name__ == "__main__":
    main()
