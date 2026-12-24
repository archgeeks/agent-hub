"""hub 命令行。输出只有数字和项目名，不打印任何会话内容。"""
import argparse
import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from hubcore import config, db as hdb, indexer  # noqa: E402

LABEL = "com.agents.studio-hub"
PLIST = Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"
AGENT_NAMES = {"claude": "Claude", "codex": "Codex", "antigravity": "Antigravity", "antigravity-cli": "Antigravity CLI"}


def url():
    return f"http://127.0.0.1:{config.PORT}/"


def running():
    try:
        with urllib.request.urlopen(url() + "api/ping", timeout=1) as r:
            return r.status == 200
    except OSError:
        return False


def print_counts(db):
    ov = indexer.overview(db)
    t = ov["totals"]
    print("会话：" + "，".join(f"{AGENT_NAMES.get(k, k)} {v}" for k, v in sorted(t.items())) + f"，合计 {sum(t.values())}")
    kinds = {"project": "项目", "pending": "待确认", "bucket": "其他"}
    for kind, label in kinds.items():
        ps = [p for p in ov["projects"] if p["kind"] == kind]
        if not ps:
            continue
        print(f"\n{label}（{len(ps)}）")
        for p in ps:
            parts = "，".join(f"{AGENT_NAMES.get(a, a)} {n}" for a, n in sorted(p["sessions"].items()))
            print(f"  {p['name']}：{parts or '0'}")


def cmd_scan(a):
    db = hdb.connect()
    r = indexer.scan(db, full=a.rebuild)
    s = r["stats"]
    print(f"扫描 {r['seconds']} 秒：新入库或更新 {s.get('indexed', 0)}，未变 {s.get('unchanged', 0)}，"
          f"移除 {s.get('removed', 0)}，坏行 {s.get('bad_lines', 0)}")
    if r["errors"]:
        print("出错：" + "；".join(r["errors"]))
    print_counts(db)


def cmd_status(a):
    print_counts(hdb.connect())
    print(f"\n服务：{'运行中 ' + url() if running() else '未运行'}")


def cmd_serve(a):
    from hubcore import server
    srv, _ = server.serve(port=a.port)
    print(f"Agent Hub ｜ 数智中台：http://127.0.0.1:{a.port or config.PORT}/", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


def cmd_open(a):
    if not running():
        if PLIST.exists():
            subprocess.run(["launchctl", "kickstart", f"gui/{os.getuid()}/{LABEL}"], capture_output=True)
        else:
            log = config.HUB_HOME / "logs"
            log.mkdir(parents=True, exist_ok=True)
            subprocess.Popen([sys.executable, __file__, "serve"], stdout=open(log / "serve.log", "a"),
                             stderr=subprocess.STDOUT, start_new_session=True)
        import time
        for _ in range(60):
            if running():
                break
            time.sleep(0.5)
    target = url() + (a.route or "")
    subprocess.run(["open", target])
    print(target)


FAST_EVENTS = {"PreToolUse", "PostToolUse", "PreInvocation", "PostInvocation", "PreCompact", "PostCompact"}
AGENT_PROC = {"codex": "codex", "agy": "agy"}


def _agent_pid(name):
    """从钩子进程往上找 agent 进程（codex / agy），在线面板靠它对上终端。"""
    try:
        out = subprocess.run(["ps", "-axo", "pid=,ppid=,comm="], capture_output=True, text=True, timeout=2).stdout
    except Exception:
        return None
    par, comm = {}, {}
    for line in out.splitlines():
        parts = line.split(None, 2)
        if len(parts) == 3 and parts[0].isdigit():
            par[int(parts[0])], comm[int(parts[0])] = int(parts[1]), os.path.basename(parts[2].strip())
    pid = os.getppid()
    for _ in range(12):
        if comm.get(pid) == name:
            return pid
        pid = par.get(pid)
        if not pid or pid == 1:
            return None
    return None


def cmd_hook(a):
    """钩子入口：登记项目（启用即登记）+ 通知中台。必须快、永远返回 0，不往 agent 上下文里写东西。

    Claude：不输出任何内容。Codex：Stop 必须输出 JSON，给 `{}`（不阻止、不注入）。
    agy：每个事件都要 JSON，给 `{}`（实测不影响回答、不注入）。PreToolUse 绝不能接给 agy（`{}` 会拒掉工具）。
    """
    agent = a.agent or "claude"
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        data = {}
    event = (data.get("hook_event_name") or data.get("hookEventName") or a.event) if agent == "claude" else a.event
    if agent == "agy" or (agent == "codex" and event == "Stop"):
        print("{}", flush=True)
    cwd = data.get("cwd") or (data.get("workspacePaths") or [None])[0] or os.getcwd()
    if event not in FAST_EVENTS:
        try:
            from hubcore import projects as hp
            p = os.path.normpath(cwd)
            skip = [*config.CONFIG_DIRS, *config.TMP_DIRS, *config.PROTECTED_DIRS, config.QUICK_DIR]
            if not any(p == str(d) or p.startswith(str(d) + "/") for d in skip):
                d = p
                while d and d not in (str(config.HOME), "/"):
                    if os.path.isfile(os.path.join(d, "AGENTS.md")):
                        hp.ensure_project_json(d)
                        break
                    d = os.path.dirname(d)
        except Exception:
            pass
    try:
        if agent == "claude":
            path, body = "api/hook", {"event": event, "session_id": data.get("session_id")}
        else:
            tool = data.get("tool_name") or (data.get("toolCall") or {}).get("name")
            path, body = "api/live/event", {
                "agent": agent, "event": event, "sid": data.get("session_id") or data.get("conversationId"),
                "cwd": cwd, "tool": tool, "fully_idle": data.get("fullyIdle"), "pid": _agent_pid(AGENT_PROC[agent])}
        req = urllib.request.Request(url() + path, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "X-Hub": "1"})
        urllib.request.urlopen(req, timeout=0.8).read()
    except Exception:
        pass


def cmd_summarize(a):
    from hubcore import summarize
    db = hdb.connect()
    indexer.scan(db)
    keys = [a.key] if a.key else summarize.due(db)
    db.commit()
    print(f"待写摘要：{len(keys)} 个会话" + (f"，本次写 {min(len(keys), a.limit)} 个" if not a.dry_run else ""))
    if a.dry_run:
        chars = [summarize.build_prompt(db, k)[1] for k in keys]
        print(f"正文合计 {sum(chars):,} 字符（单个最多 {max(chars or [0]):,}，上限 {summarize.MAX_CHARS:,}）")
        return
    tot_in = tot_out = 0
    for k in keys[:a.limit]:
        try:
            r = summarize.summarize_one(db, k)
        except Exception as e:
            print(f"  失败：{type(e).__name__} {str(e)[:80]}")
            continue
        if r and "prompt_tokens" in r:
            tot_in += r["prompt_tokens"] or 0
            tot_out += (r["output_tokens"] or 0) + (r["thought_tokens"] or 0)
            print(f"  {r['seconds']} 秒，输入 {r['prompt_tokens']} token，输出 {r['output_tokens']} token")
    print(f"合计输入 {tot_in:,} token，输出 {tot_out:,} token")


def cmd_summaries(a):
    from hubcore import projects as hp
    s = hp.load_settings()
    if a.state:
        s["summaries_auto"] = a.state == "on"
        hp.save_settings(s)
    print("自动摘要：" + ("开" if s.get("summaries_auto") else "关"))


# ---------- 成果协作台（给 agent 用） ----------

def _agent_name():
    if os.environ.get("CLAUDECODE"):
        return "Claude"
    if any(k.startswith("CODEX_") for k in os.environ):
        return "Codex"
    if any("ANTIGRAVITY" in k or k.startswith("GEMINI_") for k in os.environ):
        return "Antigravity"
    return "agent"


def _root(a, path=None):
    from hubcore import items as hi
    from hubcore import projects as hp
    root = hi.find_root_for(a.project or path or os.getcwd())
    if not root and hp._under(os.path.abspath(a.project or path or os.getcwd()), config.QUICK_DIR):
        sys.exit("随手问不用登记：放进当天子文件夹（YYYY-MM-DD/）的图、PDF、网页等，中台会自动收进「随手问」和「最近交付」。"
                 "把文件路径给用户即可。")
    if not root:
        sys.exit("找不到项目根（往上没有 AGENTS.md 或 .hub/project.json）。用 --project 指定。")
    # 中台把配置目录（~/.agents、~/.claude…）、临时目录、受保护位置归进分组而不是项目：在那里登记，中台页面找不到，
    # 给出的链接是死的（2026-12-04 踩过：~/.agents 里有旧的 .hub/project.json）。直接拒绝，说清楚
    where = next((n for n, ds in (("技能与配置（配置目录）", config.CONFIG_DIRS), ("临时目录", config.TMP_DIRS),
                                  ("受保护位置", config.PROTECTED_DIRS)) if any(hp._under(root, d) for d in ds)), None)
    if where:
        sys.exit(f"{root} 在{where}里，中台不把它当项目，登记了也打不开。把成果放进某个项目文件夹再登记，"
                 "或直接把文件路径给用户。")
    pj = hp.ensure_project_json(root)
    return root, pj["id"]


def _poke():
    try:
        req = urllib.request.Request(url() + "api/hook", data=b'{"event":"item"}', method="POST",
                                     headers={"Content-Type": "application/json", "X-Hub": "1"})
        urllib.request.urlopen(req, timeout=1).read()
    except Exception:
        pass


def _notify(title, msg):
    from hubcore import live as hl
    app = hl.notifier_bin()
    if app and subprocess.run([app, "post", "--title", title, "--subtitle", hl.BRAND, "--body", msg],
                              capture_output=True, timeout=15).returncode == 0:
        return
    s = f'display notification {json.dumps(msg, ensure_ascii=False)} with title {json.dumps(title, ensure_ascii=False)}'
    subprocess.run(["osascript", "-e", s], capture_output=True, timeout=5)


def cmd_notifier(a):
    """数智中台通知程序：build 构建并登记；status 看授权和样式；test 发一条；clear 清掉全部。"""
    from hubcore import live as hl
    here = Path(__file__).resolve().parent.parent / "notifier"
    if a.action == "build":
        subprocess.run([str(here / "build.sh")], check=True, env={**os.environ, "HUB_HOME": str(config.HUB_HOME)})
        return
    app = hl.notifier_bin()
    if not app:
        sys.exit("还没构建：hub notifier build")
    if a.action == "status":
        r = subprocess.run([app, "status"], capture_output=True, text=True, timeout=10).stdout.strip()
        print(r.replace("auth=authorized", "授权：已允许").replace("auth=denied", "授权：被拒（系统设置 → 通知 → 数智中台）")
               .replace("auth=notDetermined", "授权：还没问过").replace("style=alert", "样式：持续")
               .replace("style=banner", "样式：临时（建议在系统设置 → 通知 → 数智中台 改成「持续」）").replace("style=none", "样式：不显示"))
    elif a.action == "test":
        subprocess.run([app, "post", "--id", "hub-test", "--title", "测试通知", "--subtitle", hl.BRAND,
                        "--body", "看到这条说明通知正常；悬停点叉号关掉"], timeout=15)
    elif a.action == "clear":
        subprocess.run([app, "clear-all"], timeout=10)


def cmd_relay(a):
    """远程中继：setup <网址> 生成 Mac 通行码并给出 Worker 要的哈希；status；on / off。"""
    from hubcore import relay as hr
    if a.action == "setup":
        if not a.value or not a.value.startswith("https://"):
            sys.exit("用法：hub relay setup https://hub.example.com")
        h = hr.setup(a.value)
        print(f"已写 {hr.CFG}（权限 600）。把下面这串哈希放进 Worker（在 relay/ 目录里）：\n"
              f"  echo {h} | npx wrangler@4 secret put MAC_TOKEN_HASH\n然后重启中台服务。")
        return
    if a.action == "password":
        import getpass
        p1 = getpass.getpass("远程密码（至少 8 位，所有远程设备共用）：")
        if getpass.getpass("再输一次：") != p1:
            sys.exit("两次不一样，没改")
        try:
            hr.set_password(p1)
        except ValueError as e:
            sys.exit(str(e))
        print("远程密码已设好（Mac 上只存加盐推导值）。已配对的设备下次打开要输新密码，不用重新配对。")
        return
    if a.action in ("build", "deploy"):
        from hubcore import relay_build
        r = relay_build.build()
        print(f"打包好：{r['dir']}（{r['files']} 个文件，版本 {r['version']}）")
        if a.action == "deploy":
            rc = subprocess.run(["npx", "--yes", "wrangler@4", "deploy"], cwd=str(Path(r["dir"]).parent)).returncode
            sys.exit(rc)
        return
    if a.action in ("on", "off"):
        cfg = hr._load(hr.CFG, {})
        if not cfg.get("url"):
            sys.exit("还没设置：hub relay setup <网址>")
        cfg["enabled"] = a.action == "on"
        hr._save(hr.CFG, cfg)
        _poke()
        print(f"远程中继：{'开' if cfg['enabled'] else '关'}（重启服务或等 30 秒生效）")
        return
    try:
        with urllib.request.urlopen(url() + "api/relay", timeout=2) as r:
            s = json.loads(r.read())
    except OSError:
        sys.exit("中台没在运行")
    print(f"远程中继：{s.get('url') or '未设置'} · {'开' if s.get('enabled') else '关'} · 状态 {s.get('state')}"
          + (f"（{s['error']}）" if s.get("error") else ""))
    for dv in s.get("devices", []):
        print(f"  {dv['d']}  {dv.get('name') or '（未命名）'}  {dv.get('state')}  {'在线' if dv.get('online') else ''}")


def cmd_add(a):
    from hubcore import items as hi
    root, pid = _root(a, a.paths[0])
    it = hi.add_item(root, a.paths, title=a.title, kind=a.kind, stage=a.stage, note=a.note, source=_agent_name())
    _poke()
    link = f"{url()}#/i/{pid}/{it['id']}"
    if a.notify:
        _notify("数智中台 · 新交付", it["title"])
    if a.open:
        subprocess.run(["open", link])
    verb = f"已更新（第{it.get('deliveries', 2)}次交付）" if it.get("redelivered") else "已登记"
    print(f"{verb} {it['id']} · {it['kind']} · {link}")


def cmd_inbox(a):
    from hubcore import items as hi
    db = hdb.connect()
    indexer.scan(db)
    pid = None
    if not a.all:
        root, pid = _root(a)
    box = hi.q_inbox(db, pid)
    if not box["notes"]:
        print("没有待处理的批注。")
    from hubcore import marks as hm
    shots = {}
    for r, i in {(n["root"], n["item_id"]) for n in box["notes"] if n.get("img")}:
        shots.update({(i, *k): v for k, v in hm.shots(r, i).items()})
    if shots:
        print("圈画图（编号对应下面的 #，先看图再改）：")
        for f in sorted(set(shots.values())):
            print("  " + f)
    for n in box["notes"]:
        where = f"［{n['anchor']}{' #' + str(n['no']) if n.get('no') else ''}］" if n.get("anchor") else ""
        head = f"{n['id']}  {n['project']} / {n['item_title']}（{n['kind']}，{n['item_path'] or '决定卡'}）{where}  {n['at']}"
        print(head)
        print("    " + (n["text"] or "").replace("\n", "\n    "))
        for r in n["replies"]:
            print(f"    ↳ {r['by']}：{r['text']}")
        print(f"    回复：hub reply {n['item_id']} {n['id']} \"处理说明\"")


def cmd_reply(a):
    from hubcore import items as hi
    root, pid = _root(a)
    hi.reply(root, a.item, a.note_id, a.text, done=not a.keep_open, by=_agent_name())
    _poke()
    print("已回复" + ("" if a.keep_open else "并标记已处理"))


def cmd_items(a):
    from hubcore import items as hi
    root, pid = _root(a)
    for it in hi.collect(root):
        if it.get("source") == "自动发现" and not it.get("status") and not it.get("n_notes") and not a.all:
            continue
        st = hi.STATUS.get(it.get("status"), "")
        print(f"{it['id']}  {it['kind']:<8} {st:<4} 批注 {it['n_open']}/{it['n_notes']}  {it.get('title')}")


def cmd_thumbs(a):
    from hubcore import thumbs
    db = hdb.connect()
    indexer.scan(db)
    print(f"缺封面：{len(thumbs.todo(db))} 个")
    total_ok = total_bad = 0
    while True:
        ok, bad = thumbs.run(db, limit=20)
        total_ok, total_bad = total_ok + ok, total_bad + bad
        if ok + bad == 0:
            break
    print(f"生成 {total_ok} 个，失败 {total_bad} 个")


def cmd_install(a):
    log = config.HUB_HOME / "logs"
    log.mkdir(parents=True, exist_ok=True)
    plist = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>{LABEL}</string>
  <key>ProgramArguments</key><array>
    <string>{sys.executable}</string><string>{Path(__file__).resolve()}</string><string>serve</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ProcessType</key><string>Background</string>
  <key>StandardOutPath</key><string>{log}/serve.log</string>
  <key>StandardErrorPath</key><string>{log}/serve.log</string>
</dict></plist>
"""
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"], capture_output=True)
    PLIST.write_text(plist, encoding="utf-8")
    r = subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(PLIST)], capture_output=True, text=True)
    print("已安装为开机常驻服务：" + url() if r.returncode == 0 else "安装失败：" + r.stderr.strip())


def cmd_uninstall(a):
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"], capture_output=True)
    if PLIST.exists():
        PLIST.unlink()
    print("已卸载常驻服务（索引库保留在 " + str(config.HUB_HOME) + "）")


def main():
    ap = argparse.ArgumentParser(prog="hub", description="Agent Hub ｜ 数智中台：本机项目与会话中台")
    sp = ap.add_subparsers(dest="cmd")
    s = sp.add_parser("scan", help="扫描各家会话记录并登记项目")
    s.add_argument("--rebuild", action="store_true", help="清空索引后重建")
    s.set_defaults(fn=cmd_scan)
    sp.add_parser("status", help="项目与会话数").set_defaults(fn=cmd_status)
    s = sp.add_parser("serve", help="前台运行服务")
    s.add_argument("--port", type=int)
    s.set_defaults(fn=cmd_serve)
    s = sp.add_parser("open", help="打开数智中台（没运行就先启动）")
    s.add_argument("route", nargs="?", help="如 #/search?q=日照")
    s.set_defaults(fn=cmd_open)
    sp.add_parser("install", help="装成开机常驻服务（launchd）").set_defaults(fn=cmd_install)
    s = sp.add_parser("notifier", help="数智中台通知程序：build / status / test / clear")
    s.add_argument("action", choices=["build", "status", "test", "clear"], nargs="?", default="status")
    s.set_defaults(fn=cmd_notifier)
    s = sp.add_parser("hook", help="给各家 agent 的钩子用：登记项目、报在线状态（读 stdin）")
    s.add_argument("event", nargs="?")
    s.add_argument("--agent", choices=["claude", "codex", "agy"], help="哪家 agent 的钩子（默认 claude）")
    s.set_defaults(fn=cmd_hook)
    s = sp.add_parser("summarize", help="立即写到期的会话摘要（输出只有数字）")
    s.add_argument("--limit", type=int, default=3)
    s.add_argument("--key", help="只写这一个会话，如 claude:<编号>")
    s.add_argument("--dry-run", action="store_true", help="只统计要发多少字，不调模型")
    s.set_defaults(fn=cmd_summarize)
    s = sp.add_parser("add", help="登记一个交付成果（文件、文件夹或多张图），输出中台链接")
    s.add_argument("paths", nargs="+")
    s.add_argument("--title")
    s.add_argument("--kind", choices=["image", "gallery", "pdf", "html", "doc", "table", "video", "audio", "folder", "file"])
    s.add_argument("--stage", help="阶段，如 S5")
    s.add_argument("--note", help="给用户的一句说明：这是什么、看哪里")
    s.add_argument("--open", action="store_true", help="登记后直接在浏览器打开")
    s.add_argument("--notify", action="store_true", help="弹系统通知")
    s.add_argument("--project")
    s.set_defaults(fn=cmd_add)
    s = sp.add_parser("inbox", help="看用户在中台随手留下、还没处理的批注")
    s.add_argument("--all", action="store_true", help="所有项目")
    s.add_argument("--project")
    s.set_defaults(fn=cmd_inbox)
    s = sp.add_parser("reply", help="回复一条批注（默认同时标记已处理）")
    s.add_argument("item")
    s.add_argument("note_id")
    s.add_argument("text")
    s.add_argument("--keep-open", action="store_true", help="只回复，不标记已处理")
    s.add_argument("--project")
    s.set_defaults(fn=cmd_reply)
    s = sp.add_parser("items", help="本项目的成果（默认只列登记过或有批注的）")
    s.add_argument("--all", action="store_true")
    s.add_argument("--project")
    s.set_defaults(fn=cmd_items)
    sp.add_parser("thumbs", help="补齐 PDF、网页等成果的封面").set_defaults(fn=cmd_thumbs)
    s = sp.add_parser("summaries", help="后台自动摘要开关")
    s.add_argument("state", nargs="?", choices=["on", "off"])
    s.set_defaults(fn=cmd_summaries)
    sp.add_parser("uninstall", help="卸载常驻服务").set_defaults(fn=cmd_uninstall)
    s = sp.add_parser("relay", help="远程中继（手机 / 其他电脑）：setup <网址> / password / build / deploy / status / on / off")
    s.add_argument("action", choices=["setup", "password", "build", "deploy", "status", "on", "off"], nargs="?", default="status")
    s.add_argument("value", nargs="?")
    s.set_defaults(fn=cmd_relay)
    # 真正入口在 bin/hub 的快速路径（lib/hub_run.py）；这里只为 --help 列出来、以及直接跑 hub_cli.py 时也能用
    s = sp.add_parser("run", help="经包装启动 agent（hub run claude|codex|agy …），可从中台遥控")
    s.add_argument("argv", nargs=argparse.REMAINDER)
    s.set_defaults(fn=lambda a: __import__("hubcore.remote", fromlist=["run"]).run(a.argv))
    a = ap.parse_args()
    if not a.cmd:
        ap.print_help()
        return
    a.fn(a)


if __name__ == "__main__":
    main()
