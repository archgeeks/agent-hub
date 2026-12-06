# Codex CLI 后端（钩子：2026-11-29 安装；真实会话待核对）

`~/.codex/hooks.json`（用户级）给在线 agent 面板报状态：

```json
{"hooks": {
  "SessionStart":      [{"hooks": [{"type": "command", "command": "\"$HOME/.agents/skills/studio-hub/bin/hub\" hook SessionStart --agent codex", "timeout": 5}]}],
  "UserPromptSubmit":  [...同上，事件名换掉...],
  "PreToolUse": [...], "PermissionRequest": [...], "PostToolUse": [...], "Stop": [...], "SessionEnd": [...]
}}
```

- **要在 Codex 里输入 `/hooks` 审核并信任一次**：用户级钩子默认「待审」，不信任就不跑（按内容哈希，改了要重新信任）。不用 `--dangerously-bypass-hook-trust`。
- 事件 → 状态：UserPromptSubmit / PreToolUse / PostToolUse = 干活中（带工具名）；PermissionRequest = 等你确认；Stop = 完成；SessionEnd = 下线。
- 输出：UserPromptSubmit、SessionStart 的标准输出会进模型上下文，所以 `hub hook` 对它们**什么都不输出**；Stop 要求 JSON，只回 `{}`（不阻止、不注入）。
- 钩子从自身往上找 `codex` 进程拿 pid，对上终端标签；找不到时按工作目录对。
- 没信任钩子时面板按 `~/.codex/state_*.sqlite` 里 threads.updated_at_ms 推断（20 秒内有更新算干活中），卡片标「推断」，没有「等你确认」。
- 不动 `config.toml` 的 `notify`（已被 Computer Use 占用）。
- 未核实：Codex 提示缓存的时长（面板按 60 分钟画环）。
