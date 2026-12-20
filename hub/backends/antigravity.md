# Antigravity CLI（agy）后端（实测 2026-11-29，agy 1.5.20）

全局钩子 `~/.gemini/config/hooks.json` 里一组 `studio-hub`：

```json
{"studio-hub": {
  "SessionStart":   [{"type": "command", "command": "\"$HOME/.agents/skills/studio-hub/bin/hub\" hook SessionStart --agent agy", "timeout": 5}],
  "PreInvocation":  [...], "PostInvocation": [...],
  "PostToolUse":    [{"matcher": ".*", "hooks": [...]}],
  "Stop":           [...]
}}
```

- 实测：五个事件都会触发（`agy -p` 和交互式都触发，`$HOME` 会展开）；载荷有 hookEventName、conversationId、cwd、workspacePaths、toolCall.name、Stop 的 fullyIdle / terminationReason。
- 输出：每个事件只回 `{}`；实测回答不受影响、不注入上下文（不增加 token）。
- **绝不接 PreToolUse**：返回 `{}` 会把工具调用直接拒掉（实测命令没执行）。文档列出的 decision 里没有「照默认走」的选项。
- 没有「等你批准」事件，按 Esc 打断也不报（2026-12-20，agy 1.6.1 实测，下同）。中台在它报「干活中」时自己核实：
  - 干活时转圈每 0.1 秒刷一次终端；空闲、停在批准框时隔一两秒才可能刷一下，所以看「是不是在连续刷」，不看「静止多久」。
  - 停在批准框：`conversations/<id>.db` 的 steps 表最后的步骤 `status = 9`（等待）；2 = 在跑，3 = 完成，6 = 取消。
  - 按 Esc：只有之前的 PreInvocation，没有 Stop，对话库也没有新东西；屏幕底栏从 `esc to cancel` 变回 `? for shortcuts`。
  - Stop 带 `fullyIdle=false`：这一轮已经答完，只是后台任务还在跑；任务完了它会自己醒来（PostToolUse → PreInvocation → Stop）。中台等 60 秒没接着干就算完成，标「后台任务」。
- 做实测：把 agy 复制一份改名（进程名不叫 agy，就不会出现在面板上、不推送），工作区里放 `.agents/hooks.json` 记事件，tmux 里跑，`HUB_PORT=1`；测完从 `~/.gemini/antigravity-cli/settings.json` 的 trustedWorkspaces 去掉临时目录。
- 进程：`agy`（别名 `caffeinate -i agy`，caffeinate 是它的子进程）；`presence/<对话编号>.lock` 只是空文件、不持有。
- 未核实：agy 提示缓存的时长（面板按 60 分钟画环）。
- 2026-12-04 用户报：新开 agy，只设了信任文件夹、选了模型，还没发话就弹「完成了」。日志与状态记录：那个进程（agy 1.5.24）一条钩子事件都没收到，应是发第一句话前不触发钩子（推断，未逐条核实）；面板退回推断，把设置写对话库当成干活。改：推断时数对话里用户那几步（step_type=14）的条数，进程开着期间变多才算开工；同目录另一个已接钩子的会话的对话不算到这里。
- **中文左引号（2026-12-18，agy 1.6.1 实测）**：agy 在 Mac 上默认把 Option 打出的字符当 Alt 快捷键，`“` = Option+[ → 1.6.0 起打开 Agent View，后面的字全丢；`‘`、µ ß ≈ ∆ 被吞。打字、括号粘贴、CSI-u 写法都中招。包装给 agy 设 `AGY_CLI_MAC_OPTION_AS_ALT=0`（官方开关）解决；代价是 Terminal.app 里用 Option 按 agy 的 Alt 快捷键不再起作用。
- agy 会在启动时后台自动更新程序文件，正在跑的会话仍是旧版：查问题先看 `~/.gemini/antigravity-cli/log/cli-*.log` 里的 `Language server version`。
