# UPGRADE.md —— 给 AI 的升级说明

用户说「把 agent-hub 升级到 vX.Y.Z」时：

1. 读用户机器上的 `LOCAL_CHANGES.md`（部署时建的，记着这台机器改过什么）。
2. 在仓库目录：`git stash`（有本地改动时）→ `git fetch --tags` → `git checkout vX.Y.Z`。
3. 按下面对应版本的「迁移步骤」逐条做（跨多个版本就按顺序都做）。
4. 把 `LOCAL_CHANGES.md` 里的改动重新应用（`git stash pop` 有冲突时逐个解决，拿不准就问用户）。
5. 跑 `python3 hub/tests/test_hub.py`；重启服务（macOS：`launchctl kickstart -k gui/$(id -u)/com.agents.studio-hub`）；改了 `hub/web/` 或 `hub/relay/app/` 且用远程的，再 `hub relay deploy`。
6. 按 DEPLOY.md 里相关步骤的验收再走一遍，告诉用户结果。

---

## v0.1.0

首个版本，无迁移。
