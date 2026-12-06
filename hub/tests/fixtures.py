"""造假数据：按三家 agent 的真实文件格式编一套假的家目录。内容全是编的。"""
import json
import os
import sqlite3
from pathlib import Path


def _jl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def claude_user(text, cwd, ts, **kw):
    return {"type": "user", "cwd": cwd, "timestamp": ts, "sessionId": "x",
            "message": {"role": "user", "content": text}, **kw}


def claude_asst(blocks, cwd, ts, **kw):
    return {"type": "assistant", "cwd": cwd, "timestamp": ts, "sessionId": "x",
            "message": {"role": "assistant", "content": blocks}, **kw}


def build(base):
    base = Path(base)
    home = base / "home"
    proj_a = home / "Projects" / "甲项目"
    (proj_a / "sub").mkdir(parents=True)
    (proj_a / "AGENTS.md").write_text("# 甲项目\n\n## 背景\n假的。\n\n## 当前状态\n- 第一步做完\n- 等待用户审图\n\n## 文档索引\n- docs/\n", encoding="utf-8")
    # 成果文件
    png = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                        "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")
    (proj_a / "deliverables" / "S5_造型" ).mkdir(parents=True)
    for n in ("B1.png", "B3.png"):
        (proj_a / "deliverables" / "S5_造型" / n).write_bytes(png)
    (proj_a / "deliverables" / "S8_图册.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
    (proj_a / "massing" / "审阅" / "生图台").mkdir(parents=True)
    (proj_a / "massing" / "审阅" / "生图台" / "index.html").write_text("<!doctype html><p>生图台</p>", encoding="utf-8")
    (proj_a / "node_modules" / "x" / "deliverables").mkdir(parents=True)
    (proj_a / "node_modules" / "x" / "deliverables" / "skip.png").write_bytes(png)
    (proj_a / "secret.txt").write_text("项目外不该被服务", encoding="utf-8")
    proj_b = home / "Projects" / "乙文件夹"
    proj_b.mkdir(parents=True)
    tmp = base / "tmp" / "scratch"
    tmp.mkdir(parents=True)

    # ---- Claude ----
    cp = home / ".claude" / "projects"
    cwd_a = str(proj_a / "sub")
    _jl(cp / "-x-jia" / "c1.jsonl", [
        claude_user("<command-name>/effort</command-name>\n<command-args>high</command-args>", cwd_a, "2026-11-20T01:00:00Z"),
        claude_user("请帮我做一份庭院日照分析，冬至日", cwd_a, "2026-11-20T01:01:00Z"),
        claude_user("系统注入的内容", cwd_a, "2026-11-20T01:01:01Z", isMeta=True),
        claude_asst([{"type": "thinking", "thinking": "不该入库的思考"},
                     {"type": "text", "text": "好的，我先建体块。\n\n| 项 | 值 |\n|---|---|\n| 日照 | 2 小时 |"}], cwd_a, "2026-11-20T01:02:00Z"),
        claude_asst([{"type": "tool_use", "name": "Write", "input": {"file_path": str(proj_a / "sub" / "a.py"), "content": "x"}}], cwd_a, "2026-11-20T01:03:00Z"),
        claude_user([{"type": "tool_result", "content": "不该入库的工具输出"}], cwd_a, "2026-11-20T01:03:01Z"),
        claude_asst([{"type": "text", "text": "子 agent 的话"}], cwd_a, "2026-11-20T01:03:02Z", isSidechain=True),
        {"type": "ai-title", "aiTitle": "庭院日照分析", "sessionId": "c1"},
    ])
    _jl(cp / "-x-tmp" / "c2.jsonl", [
        claude_user("在临时目录试一下脚本", str(tmp), "2026-11-21T02:00:00Z"),
        claude_asst([{"type": "text", "text": "试好了"}], str(tmp), "2026-11-21T02:01:00Z"),
    ])
    _jl(cp / "-x-tmp" / "c3.jsonl", [   # 空会话
        claude_user("元消息", str(tmp), "2026-11-21T03:00:00Z", isMeta=True),
    ])

    # ---- Codex ----
    cx = home / ".codex"
    cx.mkdir(parents=True)
    st = sqlite3.connect(cx / "state_5.sqlite")
    st.execute("create table threads(id text primary key, rollout_path text, created_at int, updated_at int, "
               "source text, cwd text, title text, archived int, created_at_ms int, updated_at_ms int, name text)")
    roll = cx / "sessions" / "2026" / "11" / "19" / "rollout-t2.jsonl"
    st.executemany("insert into threads values(?,?,?,?,?,?,?,?,?,?,?)", [
        ("t1", str(cx / "sessions/gone.jsonl"), 1763600000, 1763600900, "vscode", str(proj_b), "乙文件夹的立面推敲", 0, 1763600000000, 1763600900000, None),
        ("t2", str(roll), 1763500000, 1763500500, "exec", str(proj_a), "", 0, None, None, None),
        ("t3", "", 1763500000, 1763500500, '{"subagent":{"thread_spawn":{}}}', str(proj_a), "子线程", 0, None, None, None),
    ])
    st.commit()
    st.close()
    th = sqlite3.connect(cx / "thread_history_1.sqlite")
    th.execute("create table thread_items(thread_id text, turn_id text, item_id text, rollout_ordinal int, "
               "created_at_ms int, item_json text, item_type text, updated_at_ordinal int)")
    items = [
        ("userMessage", {"type": "userMessage", "content": [{"type": "text", "text": "立面用炭木深檐试一版"}]}),
        ("reasoning", {"type": "reasoning", "content": ["不入库"]}),
        ("commandExecution", {"type": "commandExecution", "command": "python3 build.py", "aggregatedOutput": "不入库的输出"}),
        ("fileChange", {"type": "fileChange", "changes": [{"path": str(proj_b / "facade.json"), "kind": {"type": "add"}, "diff": "+"}]}),
        ("agentMessage", {"type": "agentMessage", "text": "已经出了**两版**立面。"}),
    ]
    th.executemany("insert into thread_items values(?,?,?,?,?,?,?,?)",
                   [("t1", "u1", f"i{i}", i, 1763600000000 + i * 1000, json.dumps(d, ensure_ascii=False), t, 0)
                    for i, (t, d) in enumerate(items)])
    th.commit()
    th.close()
    _jl(roll, [
        {"type": "session_meta", "payload": {"cwd": str(proj_a)}},
        {"type": "response_item", "timestamp": "2026-11-19T00:00:00Z", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "<environment_context>不显示</environment_context>"}]}},
        {"type": "response_item", "timestamp": "2026-11-19T00:00:01Z", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "统计甲项目的面积"}]}},
        {"type": "response_item", "timestamp": "2026-11-19T00:00:02Z", "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "合计 2599 平方米"}]}},
    ])
    _jl(cx / "session_index.jsonl", [{"id": "t2", "thread_name": "甲项目面积统计", "updated_at": "x"}])
    (cx / "auth.json").write_text('{"token":"不得读取"}')

    # ---- Antigravity ----
    ag = home / ".gemini" / "antigravity"
    ag.mkdir(parents=True)
    db = sqlite3.connect(ag / "conversation_summaries.db")
    db.execute("create table conversation_summaries(conversation_id text, title text, preview text, step_count int, "
               "last_modified_time text, workspace_uris text, last_user_input_time text, nesting_depth int)")
    uri = json.dumps(["file://" + str(proj_a).replace("甲项目", "%E7%94%B2%E9%A1%B9%E7%9B%AE")])
    db.executemany("insert into conversation_summaries values(?,?,?,?,?,?,?,?)", [
        ("g1", "", "做一个景观方案的任务拆解", 12, "2026-11-22 08:00:00.5+00:00", uri, "0001-01-01 00:00:00+00:00", 0),
        ("g2", "子对话", "", 3, "2026-11-22 08:00:00+00:00", uri, "", 1),
    ])
    db.execute("create virtual table conversations_fts using fts5(conversation_id UNINDEXED, chunk_index UNINDEXED, "
               "user_step_byte_offsets UNINDEXED, agent_step_byte_offsets UNINDEXED, user_body, agent_body)")
    u1, u2 = "做一个景观方案的任务拆解", "加上婚宴草坪"
    a1, a2, a3 = "好的，先定景观轴线。", "轴线定了。", "草坪放在西侧。"
    ub = u1 + u2
    ab = a1 + a2 + a3
    L = lambda t: len(t.encode("utf-8"))
    db.execute("insert into conversations_fts values(?,?,?,?,?,?)", ("g1", -1, "", "", "", ""))
    db.execute("insert into conversations_fts values(?,?,?,?,?,?)",
               ("g1", 0, json.dumps([[0, 0], [5, L(u1)]]), json.dumps([[1, 0], [2, L(a1)], [6, L(a1 + a2)]]), ub, ab))
    db.commit()
    db.close()
    (ag / "brain" / "g1").mkdir(parents=True)
    (ag / "brain" / "g1" / "task.md").write_text("# 任务\n- [ ] 景观轴线\n- [ ] 婚宴草坪", encoding="utf-8")
    (ag / "brain" / "g1" / "task.md.resolved").write_text("不读", encoding="utf-8")

    env = {
        "HUB_USER_HOME": str(home), "HUB_HOME": str(base / "hub"),
        "HUB_CLAUDE_PROJECTS": str(cp), "HUB_CODEX_HOME": str(cx),
        "HUB_ANTIGRAVITY_DIRS": str(ag) + ":" + str(home / ".gemini" / "antigravity-cli"),
        "HUB_PROJECTS_ROOT": str(home / "Projects"), "HUB_TMP_DIRS": str(base / "tmp"),
        "HUB_SCAN_INTERVAL": "0", "HUB_LIVE_INTERVAL": "0",
        "HUB_CLAUDE_SESSIONS": str(home / ".claude" / "sessions"),
    }
    return env, {"home": home, "a": proj_a, "b": proj_b, "tmp": tmp, "claude_c1": cp / "-x-jia" / "c1.jsonl"}


if __name__ == "__main__":
    # 用法：eval "$(python3 tests/fixtures.py <目录>)" && …
    # 目录是上次造的假数据（有 .hubfx 记号）就清掉重造；造不出来时输出 false，让 && 后面的命令停下——
    # 否则什么都没导出，接着起的服务会连上真实数据（2026-12-03 踩过：临时服务连着真实中台跑了 48 秒）。
    import shutil
    import sys
    base = Path(sys.argv[1])
    try:
        if base.exists():
            if not (base / ".hubfx").exists():
                raise SystemExit(f"{base} 已存在且不是假数据目录，换一个目录")
            shutil.rmtree(base)
        base.mkdir(parents=True)
        (base / ".hubfx").write_text("tests/fixtures.py 造的假数据，可删\n")
        env, _ = build(base)
    except BaseException as e:
        print(f"fixtures 失败：{e}", file=sys.stderr)
        print("false")
        sys.exit(1)
    for k, v in env.items():
        print(f"export {k}='{v}'")
