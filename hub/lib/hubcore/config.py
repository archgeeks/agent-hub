"""路径与参数。全部可用环境变量覆盖（测试用假数据目录）。"""
import os
from pathlib import Path


def _p(env, default):
    return Path(os.path.expanduser(os.environ.get(env, str(default))))


HOME = _p("HUB_USER_HOME", "~")
HUB_HOME = _p("HUB_HOME", HOME / ".agents/hub")            # 索引库、日志、设置（可删可重建）
CLAUDE_PROJECTS = _p("HUB_CLAUDE_PROJECTS", HOME / ".claude/projects")
CODEX_HOME = _p("HUB_CODEX_HOME", HOME / ".codex")
CLAUDE_SESSIONS = _p("HUB_CLAUDE_SESSIONS", HOME / ".claude/sessions")   # 运行中会话的状态文件
ANTIGRAVITY_DIRS = [Path(p) for p in os.environ.get(
    "HUB_ANTIGRAVITY_DIRS",
    f"{HOME}/.gemini/antigravity:{HOME}/.gemini/antigravity-cli").split(":") if p]
PROJECTS_ROOT = _p("HUB_PROJECTS_ROOT", HOME / "Projects")
QUICK_DIR = _p("HUB_QUICK_DIR", PROJECTS_ROOT / "temp")      # 随手问：项目以外的零碎问题
# 这些目录下的会话归「技能与配置」（不当项目）。~/.agents 不在里面：2026-12-04 用户定它是正式项目
# （在里面开发技能、交付成果，hub add 要能登记、中台要能看）
CONFIG_DIRS = [HOME / ".claude", HOME / ".codex", HOME / ".gemini"]
# 这些目录下的会话归「临时目录」
TMP_DIRS = [Path(p) for p in os.environ.get(
    "HUB_TMP_DIRS", "/tmp:/private/tmp:/var/folders:/private/var/folders").split(":") if p]

# macOS 隐私保护的位置：后台服务读这里会卡住等系统授权，所以只按路径归类、不读写文件
PROTECTED_DIRS = [HOME / "Desktop", HOME / "Documents", HOME / "Downloads", HOME / "Library"]

HOST = "127.0.0.1"
PORT = int(os.environ.get("HUB_PORT", "8765"))
SCAN_INTERVAL = int(os.environ.get("HUB_SCAN_INTERVAL", "60"))   # 秒；0 = 不自动扫描
LIVE_INTERVAL = int(os.environ.get("HUB_LIVE_INTERVAL", "5"))     # 在线 agent 刷新（秒）；0 = 关
DOC_LIMIT = 200_000      # Antigravity 文档入库上限（字符）
TEXT_LIMIT = 100_000     # 单条消息入库上限（字符）

WEB_DIR = Path(__file__).resolve().parent.parent.parent / "web"
DB_PATH = HUB_HOME / "index.db"
SETTINGS_PATH = HUB_HOME / "settings.json"
