# DEPLOY.md —— 给 AI 的部署说明

> 读者：帮用户部署 Agent Hub 的 AI（Claude Code、Codex、Antigravity 等）。
> 这不是一键安装脚本，而是一棵决策树：**先问清用户的情况，再按分支一步步做，每步做完跑验收，验收不过就停下来查，不要跳步。**
> 人也读得懂，但写法是给 AI 执行的。English readers: the structure is the same; see README.en.md for an overview.

## 第 0 步：先读这些，再动手

1. **[SECURITY.md](SECURITY.md) 的「不可降级条款」**。移植、简化、排错时都不能破坏它们；做不到就停下来告诉用户，不要「先跑通再说」。
2. **[hub/SKILL.md](hub/SKILL.md)**：中台有哪些功能、命令和硬规则。
3. 跟用户确认下面几个问题（一次问完，用户答不上的给默认值）：

| 问题 | 决定什么 | 默认 |
|---|---|---|
| 系统是 macOS、Windows 还是 Linux？ | 第 1 步走哪个分支 | — |
| 装了哪几家 agent（Claude Code / Codex / Antigravity）？ | 第 4 步接哪几家 | 已装的都接 |
| 项目一般放在哪个文件夹？ | `HUB_PROJECTS_ROOT` | `~/Projects` |
| 要不要在手机或别的电脑上用？在国内还是国外？有没有自己的域名？ | 第 6 步走哪个分支 | 先不装远程 |
| 要不要会话摘要（要自己出 API 密钥，按量计费）？ | 第 7 步 | 不要 |
| 要不要「AI传送门」：手机微信 ↔ 电脑互传资料、agent 把成果发到你微信？（只支持 macOS，要你的微信里有 ClawBot 入口） | 第 8 步 | 不要 |

**做每一步之前**，告诉用户你要改什么文件、执行什么命令；涉及 shell 配置（`~/.zshrc` 等）、系统服务、对外部署的，先备份、先征得同意。

---

## 第 1 步：判断系统

### macOS（完整支持）
直接走第 2 步。

### Windows / Linux（可以移植，未经实测）
中台的核心——扫描会话、索引、搜索、网页、成果查看、远程加密通道——是纯 Python 标准库，可以直接跑。下面这些地方和 macOS 绑定，要替换（在代码里搜关键字就能找到位置）：

| 适配点 | macOS 现在的做法（代码位置） | Windows 建议 | Linux 建议 |
|---|---|---|---|
| 常驻服务 | launchd（`hub_cli.py` 的 `cmd_install`） | 任务计划程序（登录时启动、失败重启） | systemd 用户服务 |
| 端到端加密的 AES-CTR | 系统 CommonCrypto（`lib/hubcore/e2e.py`，ctypes） | 换成 `cryptography` 库（会多一个依赖），或 Windows CNG | `cryptography` 库或系统 OpenSSL（ctypes） |
| 系统通知 | 自带 Swift 小程序（`notifier/`），退回 osascript | toast 通知（如 PowerShell） | `notify-send` |
| 点卡片跳回终端 | Terminal.app（osascript，`live.py`） | 先不做（Windows Terminal 没有现成办法），卡片只显示状态 | 视终端而定，可先不做 |
| 遥控包装 `hub run` | pty（`remote.py`、`hub_run.py`） | 要用 ConPTY 重写，**工作量最大**；不做也行，只是不能遥控 | pty 基本可用 |
| 成果封面 / 大图预览 | qlmanage、sips（`thumbs.py`、`relay.py`） | Pillow + pdftoppm + ffmpeg | 同左 |
| 人在不在电脑前 | ioreg（`presence.py`） | GetLastInputInfo | xprintidle |
| 外部工具路径 | Homebrew 路径（`relay.py` 的 `TOOL_PATH`） | PATH 查找 | PATH 查找 |

规则：
- **加密实现换了以后，必须让 `tests/test_hub.py` 里端到端加密互通的测试全部通过**（Python 加密 ↔ 浏览器 WebCrypto 逐字节一致），否则手机连不上，或者更糟：连得上但不安全。
- 做不了的适配点就先关掉对应功能，在用户的 `LOCAL_CHANGES.md` 里记下来，**不要用不安全的方式绕过**。
- 改了什么都记进 `LOCAL_CHANGES.md`（见第 9 步）。

---

## 第 2 步：装依赖

- **Python 3.10 及以上**（作者实测 3.14）。macOS 自带的是 3.9，在 3.9 上遥控包装的 3 项测试不过，所以建议 `brew install python`。
- 中台本体**没有第三方 Python 依赖**。
- 可选：`ffmpeg`（远程看视频的预览版）、`poppler`（远程逐页看 PDF）。macOS：`brew install ffmpeg poppler`。
- 远程用 Cloudflare 中继时，要 Node.js（为了 `npx wrangler`）。

**验收**：`python3 --version` ≥ 3.10。

## 第 3 步：装中台

```sh
git clone https://github.com/archgeeks/agent-hub.git ~/agent-hub
mkdir -p ~/.agents/skills
ln -s ~/agent-hub/hub ~/.agents/skills/studio-hub        # 中台按「技能」的位置约定运行
~/.agents/skills/studio-hub/bin/hub install               # macOS：装成开机常驻服务
```

- 软链接的位置 `~/.agents/skills/studio-hub` 不要改：各家钩子的命令里写的是这个路径。
- 项目放在别处时，先 `export HUB_PROJECTS_ROOT=…`（并写进 shell 配置），再 install。
- 数据目录是 `~/.agents/hub/`（索引、设置、日志），可删可重建；**真相在用户的项目文件夹里**。

**验收**：
1. `cd ~/agent-hub/hub && python3 tests/test_hub.py` 全部通过（Windows/Linux 上，跳过的系统相关测试要如实告诉用户）。
2. 浏览器打开 http://127.0.0.1:8765/ ，能看到项目列表；`hub status` 有项目数和会话数。

## 第 4 步：接上 agent（装了哪家接哪家）

| agent | 做什么 | 说明 |
|---|---|---|
| Claude Code | `~/.claude/settings.json` 加三个钩子 | [hub/backends/claude.md](hub/backends/claude.md) |
| Codex | `~/.codex/hooks.json` 加钩子，**然后在 Codex 里输入 `/hooks` 信任一次** | [hub/backends/codex.md](hub/backends/codex.md) |
| Antigravity | `~/.gemini/config/hooks.json` 加一组钩子；**绝不接 PreToolUse**（返回 `{}` 会拒掉工具调用） | [hub/backends/antigravity.md](hub/backends/antigravity.md) |

可选：遥控。把 shell 里的别名改成经 `hub run` 启动（改之前先备份 shell 配置，并告诉用户怎么恢复）：

```sh
alias claude='~/.agents/skills/studio-hub/bin/hub run claude'
alias codex='~/.agents/skills/studio-hub/bin/hub run codex'
alias agy='~/.agents/skills/studio-hub/bin/hub run agy'
```

**验收**：在一个项目文件夹里开一个会话，说一句话 → 中台首页「在线 agent」出现这张卡（接了钩子的不标「推断」）；经别名启动的标「可遥控」。

## 第 5 步（可选）：一份规则、一个技能目录，三家共用

按 [agents-md/WIRING.md](agents-md/WIRING.md) 接线：全局规则放 `~/.agents/AGENTS.md`，技能放 `~/.agents/skills/`。模板见 [agents-md/AGENTS.template.md](agents-md/AGENTS.template.md)，**按用户的实际情况改，不要原样照抄**。

**验收**：三家各开一个新会话，问「你读到的全局规则第一条是什么」，三家答得一样。

## 第 6 步（可选）：远程（手机、别的电脑）

先按用户情况选：

```
只在家里这台电脑上用 ──────────────→ 跳过，不装远程
要在手机或别的电脑上用 ─────────────→ 装中继。中台只听本机（127.0.0.1），没有局域网 / 组网直连模式，
                                       远程一律经中继：配对 + 密码 + 端到端加密都在这一路上（不要为了省事把 8765 端口开到局域网或公网）
有自己的域名，在国外 ───────────────→ Cloudflare 中继（下面 6A）
在国内 ─────────────────────────────→ 先用 Cloudflare 中继（6A），看视频靠预览版；嫌慢再等 Node 版（计划中），
                                       自建时大陆服务器的域名要备案，香港服务器免备案
```

### 6A：Cloudflare 中继
前提：一个托管在 Cloudflare 的域名，打算用它的一个子域名（如 `hub.example.com`）。Workers 免费额度够个人用。

```sh
~/.agents/skills/studio-hub/bin/hub relay setup https://hub.example.com   # 生成 Mac 通行码；按示例生成 relay/wrangler.toml
cd ~/.agents/skills/studio-hub/relay
npx wrangler@4 login                                                       # 用户自己在浏览器里登录 Cloudflare
echo <上一步给出的哈希> | npx wrangler@4 secret put MAC_TOKEN_HASH
~/.agents/skills/studio-hub/bin/hub relay password                         # 用户自己设远程密码（≥8 位），不要替用户设
~/.agents/skills/studio-hub/bin/hub relay deploy
launchctl kickstart -k gui/$(id -u)/com.agents.studio-hub                  # 重启中台（macOS）
```

- `relay/wrangler.toml` 含用户的域名，被 .gitignore 排除；仓库里只有 `wrangler.example.toml`。
- 远程密码、配对，**只能用户本人在电脑上操作**，AI 不代设、不代扫码。

**验收**：
1. 本机中台首页「远程设备」显示「已连上中继」。
2. 用户用手机扫码配对 → 输远程密码 → 看到在线面板。
3. 手机上「⋯ → 测速」有结果；打开一个视频能播。
4. （可选）「⋯ → 开启通知」，电脑上「测试通知」能收到。

## 第 7 步（可选）：会话摘要

默认关闭。用户要用的话，在 `~/.agents/hub/config.json` 写（三选一，或者写插件）：

```json
{"summary": {"provider": "anthropic", "api_key_file": "~/.agents/hub/keys/anthropic.key"}}
{"summary": {"provider": "gemini", "model": "gemini-3.1-flash-lite", "api_key_file": "~/.agents/hub/keys/gemini.key"}}
{"summary": {"provider": "openai", "model": "<模型名>", "base_url": "https://…/v1", "api_key_file": "~/.agents/hub/keys/openai.key"}}
```

- 密钥文件权限设成 600；常驻服务读不到用户终端里的环境变量，所以用文件。
- `anthropic` 要先 `python3 -m pip install anthropic`；默认模型 `claude-opus-5-5`，可写 `"model"` 改。
- 插件：`{"provider": "plugin", "plugin": "~/路径/x.py"}`，文件里提供 `call(prompt, system, schema) -> (dict, usage)`。
- **摘要不要配成调用 `claude -p` / `codex exec`**：那等于中台自行在后台花用户的订阅额度，见 SECURITY.md 第 8 条。（用户自己或其 agent 按需运行这些命令另当别论，以各家条款为准。）

**验收**：`hub summarize --limit 1` 写出一份摘要。

## 第 8 步（可选）：AI传送门（手机微信 ↔ 电脑的收发台）

代码在 `portal-wechat/`（技能 `wechat-intake`），先读 [portal-wechat/SKILL.md](portal-wechat/SKILL.md)。它是独立于中台的常驻小程序：用微信官方的 **ClawBot** 通道（iLink 协议），把用户在手机上发给它的文字、图片、文件、语音落到本机 `~/WeChatInbox/`，也把 agent 投来的文件发回用户微信。中台装了它会自动多出「AI传送门」栏目。

**先跟用户讲清楚这些，再决定装不装**（不是所有人都适合）：
- 只支持 **macOS**（用到钥匙串、launchd、系统自带的 openssl、swift）；零第三方依赖，只要 Python 3.10+。
- 用户的手机微信里要能找到 **「微信 ClawBot」**（页面上有「我的 ClawBot」「连接新的 OpenClaw」）。找不到就装不了：ClawBot 对哪些版本、地区开放以腾讯为准，本仓库无法保证。
- **一个微信号同时只能连一个 ClawBot**：用户之前连过别的 OpenClaw，扫码时会被提示断开旧的。
- 用户要先阅读并同意微信的《ClawBot 功能使用条款》（在 ClawBot 页面底部）。消息经腾讯中转，条款写明不在服务器保存内容，但会记 IP、设备等日志。
- 已知限制（实测）：
  - 在别的聊天里**转发**不到 ClawBot（转发对象列表里没有它），要在 ClawBot 对话里点「+ → 文件 / 相册」发；**合并转发的聊天记录发不了**，群聊上下文用长截图。
  - 用户每发一句话，bot **最多回约 10 条**；用户 24 小时没说话，bot 就发不出去。出件超量时传送门会排队，并提示用户「回个字继续」。
  - 电脑 → 手机受上行网速影响，几十 MB 的文件可能要好几分钟。

**安装**（每步做完跑验收）：

1. 装技能：`ln -s ~/agent-hub/portal-wechat ~/.agents/skills/wechat-intake`（仓库在别处就换路径）。
   验收：`python3 -I ~/.agents/skills/wechat-intake/tests/test_offline.py` 全部通过（不联网、不碰钥匙串和剪贴板）。
2. 扫码绑定：在终端运行 `~/.agents/skills/wechat-intake/bin/wxintake.py login`。Mac 上会弹出二维码，**让用户用手机微信扫码并在手机上确认**；手机要求输入数字时，把数字写进命令提示的文件。凭据只进钥匙串。
   验收：输出 `STATUS=confirmed`；`wxintake.py status` 里 `keychain_has_token: true`。
3. 装成常驻服务：`wxintake.py install`（launchd `com.agents.wechat-portal`，开机自启、崩了 10 秒内拉起）。
   验收：`wxintake.py status` 里 `running: true`；中台侧栏出现「AI传送门」（刷新页面）。
4. 端到端试一次：请用户在手机 ClawBot 对话里发 `#测试`，再用「+ → 文件」发一个小文件。
   验收：用户收到「已开批」「已收 1 条」回执；`~/WeChatInbox/` 里出现批次文件夹，`manifest.json` 里文件的哈希与原件一致。
   再试出件：`wxintake.py send <一个小文件> --agent "<你是谁>" --note 测试`，用户微信里收到说明行和文件。
5. 接规则：把 [agents-md/AGENTS.template.md](agents-md/AGENTS.template.md) 里「AI传送门」一节放进用户的全局规则（用户说「发到我微信」「拉一下微信资料」时各家 agent 照技能办）。项目要自动对应时，在项目 `AGENTS.md` 写一行 `微信标签：#项目简称`。
6. 记进 `LOCAL_CHANGES.md`：装了传送门、launchd 服务名、收件箱和状态目录位置；卸载方法 `wxintake.py uninstall`（收件箱和钥匙串凭据保留，要删凭据用 `wxintake.py logout`）。

**排错**：日志 `~/Library/Application Support/WeChatIntake/intake.log`（只记元数据，不记内容）。回执不来先看 `wxintake.py status`：`login_state: stale` = 绑定失效（Mac 会弹通知），重跑 `login`；`reply_window_open: false` 或配额用完 = 请用户随便发个字。

## 第 9 步：记下改了什么（升级时要用）

在用户机器上建 `~/agent-hub/LOCAL_CHANGES.md`（已在 .gitignore 里，只留在用户本机），记：

- 系统、Python 版本、装了哪几家 agent、远程用的哪种方式、装没装 AI传送门。
- 动过的仓库外文件（钩子、shell 别名、服务配置）和恢复方法。
- 改过的仓库内代码（尤其 Windows/Linux 适配）：改了哪个文件、为什么。

以后用户说「升级 agent-hub」，读 [UPGRADE.md](UPGRADE.md) 和这份记录，先 `git stash` 本地改动、拉新版本、按 UPGRADE.md 迁移，再把 LOCAL_CHANGES.md 里的改动重新应用、跑测试。

---

## 排错入口

- 服务日志：`~/.agents/hub/logs/serve.log`；远程：`logs/remote.log`（只记操作和路径，不记内容）。
- 中台打不开：`hub serve` 前台跑看报错；端口被占用就改 `HUB_PORT`。
- 在线面板没卡片：钩子没生效（Codex 没 `/hooks` 信任最常见），或 agent 进程不在本机终端里。
- 手机连不上：中继域名的 DNS、`wrangler.toml` 的路由、`MAC_TOKEN_HASH` 是否和 `relay.json` 一致；`hub relay status`。
- **开发和排错时不读用户真实会话的正文**，只看计数和结构；要调界面用 `tests/fixtures.py` 的假数据。
