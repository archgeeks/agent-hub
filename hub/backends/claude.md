# Claude Code 后端（已实测 2026-11-27）

`~/.claude/settings.json`：

```json
"hooks": {
  "SessionStart": [{"hooks": [{"type": "command", "command": "\"$HOME/.agents/skills/studio-hub/bin/hub\" hook SessionStart", "timeout": 5}]}],
  "Stop":         [{"hooks": [{"type": "command", "command": "\"$HOME/.agents/skills/studio-hub/bin/hub\" hook Stop", "timeout": 5}]}],
  "SessionEnd":   [{"hooks": [{"type": "command", "command": "\"$HOME/.agents/skills/studio-hub/bin/hub\" hook SessionEnd", "timeout": 5}]}]
}
```

- 钩子从 stdin 读 `session_id`、`cwd`、`hook_event_name`；不输出任何内容（SessionStart 的输出会进对话上下文），恒返回 0；实测一次约 0.07 秒。
- 同一文件里 `cleanupPeriodDays: 365`（会话保留期，原默认 30 天）。
- 以后可试：Channels（研究预览）把中台反馈推进正在开着的会话；需每次 `--channels` 显式开启。
