# agent-hub（Agent Hub ｜ 数智中台）

给来开发、修改本仓库的 AI 和人。用户部署请看 DEPLOY.md。

## 背景
一套本机的 agent 中台：统一查看和管理 Claude Code、Codex、Antigravity 三家命令行 agent 的项目、会话、成果和在线状态，手机经自建中继端到端加密远程使用。作者自用版整理开源（MIT，ArchGeek）。
开源方式是「给 AI 看的部署说明 + 框架方法 + 必要代码」，不是一键安装程序。

## 原则（改代码前必读）
- SECURITY.md 的不可降级条款；docs/design.md 的设计取舍。
- 只读各家 agent 的本机记录，不碰登录凭据，不在后台用订阅额度；摘要只走用户自己的 API 密钥或插件，默认关闭。
- 中台本体只用 Python 标准库；网页原生 JS，无构建步骤。
- 开发时不读真实会话正文：用 `hub/tests/fixtures.py` 的假数据。

## 约定
- 代码在 `hub/`（可直接作为技能装到 `~/.agents/skills/studio-hub`）；中继在 `hub/relay/`；架构与代码地图见 `hub/references/架构.md`。
- 改前改后跑 `python3 hub/tests/test_hub.py`；动了远程，按架构文档在本机用 wrangler dev + 假数据整链路测。
- 示例、测试数据一律用编造的名字和 `hub.example.com`，不出现任何真实项目、人名、域名。
- 提交前钩子跑 `tools/privacy_scan.py`（读仓库外的禁用词清单，`tools/install_hooks.sh` 安装）；有命中就不提交。
- 提交、推送、发版只在作者明确要求时做。
- 作者本机另有 `docs/private/`（不在仓库里）：进度与决定记录在 `docs/private/状态与进展.md`，新会话先读它（如果存在）。

## 发版
1. 更新 CHANGELOG.md、UPGRADE.md（给 AI 的迁移步骤）。
2. 测试全过、隐私扫描 0 命中。
3. 打标签 `vX.Y.Z`，GitHub Release 附 CHANGELOG 对应段落。

## 文档索引
- README.md / README.en.md：是什么、能做什么。
- DEPLOY.md：给 AI 的部署决策树（含 Windows / Linux 适配表）。
- UPGRADE.md：升级步骤。
- SECURITY.md：安全模型、不可降级条款。
- docs/design.md：设计取舍与实测数字。
- docs/relay-protocol.md：中继协议（移植必读）。
- agents-md/：三家共用规则模板与接线说明。
- hub/SKILL.md：功能、命令、硬规则；hub/references/架构.md：架构与代码地图；hub/backends/：三家的钩子接法。
