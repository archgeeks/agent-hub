# 一份规则、一个技能目录，三家共用：接线方法

目标：全局规则只有一份 `~/.agents/AGENTS.md`，技能只有一个目录 `~/.agents/skills/`，Claude Code、Codex、Antigravity 都读它们。改一处，三家同时生效。

> 以下为作者机器上实测的接法（2026-12：Claude Code 2.1.x、Codex 0.174、Antigravity CLI 1.5.25）。各家版本更新后路径可能变；**接完一定跑验收**。

## 全局规则

| agent | 它从哪读全局规则 | 接法 |
|---|---|---|
| Claude Code | `~/.claude/CLAUDE.md` | 文件首行写 `@~/.agents/AGENTS.md`（`@` 是引用），下面可以再写只给 Claude 的几行 |
| Codex | `~/.codex/AGENTS.md` | 软链接：`ln -s ~/.agents/AGENTS.md ~/.codex/AGENTS.md` |
| Antigravity | `~/.gemini/GEMINI.md`、`~/.gemini/AGENTS.md`，或 `~/.gemini/config/` 下的同名文件和 `rules/` | 软链接：`mkdir -p ~/.gemini/config && ln -s ~/.agents/AGENTS.md ~/.gemini/config/AGENTS.md` |

- 已有这些文件的，先备份、把有用的内容并进 `~/.agents/AGENTS.md`，再换成引用或软链接。
- 项目级：三家都读项目根目录的 `AGENTS.md`（Antigravity 还读 `GEMINI.md`、`.agents/rules/*.md`），所以项目里只写一份 `AGENTS.md`。
- Antigravity 同时读到同一文件的多个软链接时会自动去重。

## 技能

| agent | 接法 |
|---|---|
| Codex | 原生读 `~/.agents/skills/`，不用接 |
| Antigravity | `~/.gemini/config/skills.json` 写 `{"entries": [{"path": "<你的家目录>/.agents/skills"}]}`（写绝对路径） |
| Claude Code | 把 `~/.agents` 当成一个本地插件加载：建 `~/.agents/.claude-plugin/plugin.json`，内容 `{"name": "agents", "description": "共用技能"}`；启动时带 `--plugin-dir ~/.agents`（写进 claude 的别名）。技能会显示为 `agents:技能名` |

和中台的遥控别名合在一起，Claude 的别名是：

```sh
alias claude='~/.agents/skills/studio-hub/bin/hub run claude --plugin-dir ~/.agents'
```

## 验收

1. 三家各开一个新会话，问：「你读到的全局规则里，第一条是什么？」三家答得一样。
2. 改 `~/.agents/AGENTS.md` 里一个字，三家新会话都能看到。
3. 三家各问：「你能用哪些技能？」都列出 `~/.agents/skills/` 里的技能（Claude 显示为 `agents:…`）。
