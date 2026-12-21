# UPGRADE.md —— 给 AI 的升级说明

用户说「把 agent-hub 升级到 vX.Y.Z」时：

1. 读用户机器上的 `LOCAL_CHANGES.md`（部署时建的，记着这台机器改过什么）。
2. 在仓库目录：`git stash`（有本地改动时）→ `git fetch --tags` → `git checkout vX.Y.Z`。
3. 按下面对应版本的「迁移步骤」逐条做（跨多个版本就按顺序都做）。
4. 把 `LOCAL_CHANGES.md` 里的改动重新应用（`git stash pop` 有冲突时逐个解决，拿不准就问用户）。
5. 跑 `python3 hub/tests/test_hub.py`；重启服务（macOS：`launchctl kickstart -k gui/$(id -u)/com.agents.studio-hub`）；改了 `hub/web/` 或 `hub/relay/app/` 且用远程的，再 `hub relay deploy`。
6. 按 DEPLOY.md 里相关步骤的验收再走一遍，告诉用户结果。

---

## 下一版（未发布）

- 可选的 AI传送门（`portal-wechat/`）：不装不用做任何事；要装按 DEPLOY.md 第 8 步。
- 网页成果取原件、「发到微信」续聊提示、断网自动重试：重启中台和传送门（`com.agents.wechat-portal`，装了才有），用远程的再 `hub relay deploy`。
- 文件管理器、下载提速：同样先重启中台，再 `hub relay deploy`（中继程序这次有改动）。
- 大文件直传：先重启中台，再 `hub relay deploy`。只做了一半也能用：新页面配旧 Mac 退回原来的上传（100MB 以内），旧页面配新 Mac 照旧。
- 中台多了 `web/portal.js`：用远程的要 `hub relay deploy` 一次。

## v0.1.0

首个版本，无迁移。
