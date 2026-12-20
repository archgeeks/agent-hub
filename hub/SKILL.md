---
name: studio-hub
description: Agent Hub ｜ 数智中台（简称中台）——本机项目与会话中台：自动登记本机所有项目（项目即文件夹），汇总 Claude Code、Codex、Antigravity 的历史会话，可按项目浏览、全文搜索、在终端接着会话继续；在线面板看此刻谁在干活、谁在等你；agent 在终端交付阶段性成果时用 hub add 登记并给出链接，用户点开就能看图、看 PDF、看页面；手机经自建中继端到端加密远程使用。用户提到数智中台、Agent Hub、中台、总控台、在线 agent、历史会话、项目回顾、看成果、最近交付、hub 时使用。
---

# Agent Hub ｜ 数智中台（技能 studio-hub）

对外称「Agent Hub ｜ 数智中台」，口头简称「中台」。技术名（技能目录 studio-hub、命令 hub、数据目录 `~/.agents/hub/`、项目里的 `.hub/`、服务 com.agents.studio-hub）不随产品名变。
架构、代码地图、继续开发的步骤见 `references/架构.md`；部署见仓库根目录的 DEPLOY.md；安全模型见 SECURITY.md。

浏览器打开 http://127.0.0.1:8765/ （开机常驻）。外观有白天 / 夜晚 / 跟随系统三档（顶栏右上按钮；手机远程在「⋯」里），每台设备各自记住。命令 `~/.agents/skills/studio-hub/bin/hub`：

| 命令 | 作用 |
|---|---|
| `hub open [路由]` | 打开中台（没运行就先启动） |
| `hub scan [--rebuild]` | 立即扫描；`--rebuild` 清空索引重建。服务每 60 秒自动扫一次 |
| `hub status` | 项目与会话数 |
| `hub install` / `hub uninstall` | 装成 / 卸载开机常驻服务（macOS launchd：`com.agents.studio-hub`） |
| `hub serve [--port]` | 前台运行（调试用） |
| `hub add … [--open]` | 登记交付成果，输出中台链接（见下） |
| `hub inbox [--all]` / `hub reply` | 读用户在成果下留的批注 / 回复并标记已处理 |
| `hub items [--all]` | 本项目成果 |
| `hub run <claude\|codex\|agy> [参数…]` | 经透明包装启动 agent，在线面板和手机上可「遥控」（见下） |
| `hub hook <事件> [--agent codex\|agy]` | 给各家钩子用：登记项目、报在线状态（读 stdin，恒返回 0，不往上下文写东西） |
| `hub relay setup\|password\|build\|deploy\|status\|on\|off` | 远程中继（见下） |
| `hub notifier build\|status\|test\|clear` | 系统通知程序（macOS） |
| `hub thumbs` | 补齐成果封面 |
| `hub summaries [on\|off]` / `hub summarize [--limit N] [--key K]` | 会话摘要（可选功能，默认关闭，见下） |

## 项目即文件夹
- 会话的工作目录往上找，最近一个有 `AGENTS.md` 或 `.hub/project.json` 的文件夹就是项目根；有 AGENTS.md 的当场写 `.hub/project.json`（固定编号，文件夹改名后靠它找回历史会话）。
- 没有 AGENTS.md：项目根目录（默认 `~/Projects`，可配置）下取第一级文件夹，其他地方取 git 根或工作目录 → 「待确认」，在中台点「收入」才写文件；点「忽略」记入 `~/.agents/hub/settings.json`。
- `~/.claude`、`~/.codex`、`~/.gemini` 下 → 「技能与配置」；临时目录 → 「临时目录」。这些位置 `hub add` 会被拒绝（中台看不到，不给死链接）。
- 中台网页里可以新建项目（建文件夹 + 简短 AGENTS.md + `input/`）、上传文件、在项目里开新会话；也可以从中台移除项目（只改登记，会话记录不删；文件夹可选移到废纸篓，仅本机）。
- 上传（网页终端含回看、新会话弹窗、随手问共用）：输入框左边「+」选文件，或把文件拖进来、直接粘贴截图；放到项目（或随手问文件夹）的 `input/<日期>/`（如 `input/20261207/`），同名不覆盖，单个 ≤20GB（Mac 硬盘至少留 5GB）；传完在输入框写一句「我上传了文件到 input/20261207/：…」，不替你发送。agent 工作目录不是项目根时写绝对路径；不在项目里的终端不能传。
- 大文件直传（`web/xfer.js`、`lib/hubcore/bigup.py`，上面几处和项目页「上传文件」共用）：几块同时传，按网速自动调；8MB 以上在顶部显示速度、剩余时间，可取消；断线自动接着传；刷新了页面或 Mac 中台重启过，重新选同一个文件只补没到的（3 天内）；传完 Mac 从硬盘重读、逐块校验，全对才出现正式文件，并写明放在哪。没传完时项目 `input/` 里是隐藏文件 `.<编号>.upload`，不要动它。

## 成果查看（给 agent 的约定）
中台的定位：交互主舞台是 CLI 终端；中台只做两件事——① 全局了解、回顾项目（含此刻各终端 agent 的状态）；② agent 交付的阶段性成果点链接就能直观查看。不在中台做选择题、不推审批流程。
- **交付要用户看的成果**：`hub add <文件|文件夹|多张图> --title … [--note 一句说明] [--stage S5] [--open]`，把输出的链接贴给用户。要用户定的事在终端里问，不登记成卡片。
  - 文件夹：有 `index.html` 当网页；全是图当图集；混合内容当「文件夹」成果。不能登记整个项目根。
  - 同一成果再 `hub add` 是**更新原条**（输出「已更新（第N次交付）」）。
- 用户在成果下留了批注、说「看看中台批注」时：`hub inbox`，处理后 `hub reply <成果编号> <批注编号> "做了什么"`。
- 自动发现：`deliverables/**`、`outputs/**`、`output/**`、`成果/**`、任何 `审阅/` 下的 `index.html`；项目可在 `.hub/watch.json` 里补 `include` / `exclude`。
- 查看器：图片、图集（放大、翻页、两张滑杆对比）、PDF、网页、Markdown、CSV、视频、音频、文件夹；标记（通过 / 需修改 / 否决）和批注可选。封面缓存在 `~/.agents/hub/thumbs/`，不写项目。
- 数据：`.hub/items/<编号>.json`（登记、标记），`.hub/feedback/<编号>.jsonl`（批注、回复，只追加）。

## 随手问
项目以外的零碎问题。文件夹默认 `~/Projects/temp`（`HUB_QUICK_DIR` 可改），里面的会话归「随手问」，不当项目；当天子文件夹和根目录下能直接看的文件自动算交付。侧栏「随手问」里写问题、选 agent，会新开 Terminal 运行官方 CLI。

## Flow 控制台
侧栏「随手问」下面。显示 omni 技能 `scripts/flow.py` 出图、出视频的进度、点数和每张图、每条视频的缩略图（点开在当前页全屏看 / 播放，✕、Esc、返回手势关）；侧栏角标：跑着显示 2/5，要你动手显示红色 !。
- 脚本把状态写进 `~/.agents/hub/flow/<编号>.json`，中台只读；中台不启动生成、不调模型、不替用户点。页面上能按的只有：停止（当前这条出完停）、登录好了继续、打开 Flow 窗口（仅 Mac 本机）。
- 通知：要登录 / 要确认声明、停下、卡住、意外中断才发（Mac 通知 + 手机推送，规则同在线 agent）；完成不发。

## 传送门（可选）
侧栏「Flow 控制台」下面。装了消息传送门（手机聊天应用与本机之间的收发台，例如 wechat-intake 技能的「AI传送门」）才出现；没装看不到。
- 传送门是独立程序：自己持有凭据、自己收发，写一份公开状态文件（默认 `~/Library/Application Support/WeChatIntake/status.json`，`HUB_PORTAL_STATUS` 可改），里面声明台账位置和「投发送单」的命令 `send_cmd`。中台只读状态和台账，你亲手点发送时调用 `send_cmd`；中台不读凭据、不直接联网发消息。
- 页面：状态卡（在线、回复窗口、出件箱排队）；本机上的发送区（拖文件 / 选文件 / 粘贴截图 / 一段文字 / 发送剪贴板）；收发时间线（只有元数据；本机上可复制收到的文字、在访达中显示）。成果页多一个「发到<传送门名>」按钮，本机和手机都有。
- 待分拣：没对上项目的批次列在栏目顶部，可「归入项目」（下拉选项目）或「忽略」（点两次确认）；侧栏角标显示待分拣数。都经传送门声明的 `cli`（`assign` / `skip`）执行。
- 手机上有「发到 Mac」：文字或图片放进 Mac 剪贴板（`/api/portal/clip`；图片经 `/api/portal/upload?to=mac`，heic 先转 png，暂存用完即删）。
- 远程白名单：`GET /api/drop`、`/api/drop/file/…`，`POST /api/drop/seen`、`del`（都只认这台设备自己的）；`GET /api/portal`，`POST /api/portal/send-item`、`assign`、`skip`、`clip`、`upload`；「发到手机」发送区、复制收到的文字、访达只在本机。

### 发到我的设备（自己的通道，不经聊天应用）
- 传送门页两张卡片，去向分开：**发到我的设备**（自建中继端到端加密，默认 iPhone，下拉选其他已配对设备）和 **发到微信**（经传送门程序）。拖入、粘贴、「放入剪贴板内容」都先留在框里，点发送才走。
- 文字、图片、文件都行（单个 ≤100MB，一次 ≤30 个）。对方收到通知（只说来了什么，不带正文和文件名），在它的传送门页里复制、看图、下载；Mac 上显示 未取 / 已看到 / 已取走 / 已过期。
- 只暂存在 Mac 的 `~/.agents/hub/drops/`，**从发出起 1 小时删**（没取的也删），可提前删；撤销设备时发给它的马上删。只有选中的那台设备看得到。
- 给设备起名：「远程设备」面板里点「改名」（只在本机）。

## 在线 agent（首页顶部）
- 此刻开在终端里的 Claude / Codex / agy 一张卡一个：项目名、会话主题；左边条是 agent 色（Claude 橙、Codex 绿、Antigravity 蓝）；状态：等你确认 = 红、完成 = 灰底 ✓、干活中 = 边条加粗 + 底部流动条、空闲 = 边条变淡；按「等你确认 > 完成·未看 > 干活中 > 空闲」排。空闲卡带缓存倒计时环，Claude 卡显示上下文大小。点卡片 = 跳到那个 Terminal 标签（只支持 macOS Terminal.app）。
- 状态来源：Claude 读 `~/.claude/sessions/<pid>.json`；Codex、agy 靠全局钩子 `hub hook <事件> --agent codex|agy`（配置见 backends/）；没接钩子时按记录更新时间推断，卡上标「推断」。
- 提醒：变成「等你确认」「完成」时发系统通知 + 提示音，缓存剩 12 分钟提醒一次；你正看着那个标签时不提醒。开关在面板右上（`settings.json` 的 live_notify / live_sound / live_cache_warn）。推到手机见「远程」。
- 额度环（总览 agent 卡片右上角，5 小时已用 %）：Claude 要在 `~/.claude/settings.json` 配状态栏 `"statusLine": {"type": "command", "command": "python3 \"$HOME/.agents/skills/studio-hub/bin/statusline.py\""}`（终端底部一行：模型 思考档 · 5h / 周 / 上下文）；agy 用 `agy usage --json`，只在 agy 干活中每 5 分钟、干完时查；Codex 读日志。不读任何凭证，见 `lib/hubcore/usage.py`。
- 开销：服务每 5 秒看一次进程表和几个小状态文件；不调模型；钩子不往 agent 上下文写任何东西，不增加 token。

## 遥控（经 hub run 启动的终端）
- 启动：把 shell 里 claude / codex / agy 的别名改成 `~/.agents/skills/studio-hub/bin/hub run <agent> …`（macOS 上可在前面加 `caffeinate -i` 防睡眠）。`hub run` 在新的伪终端里原样跑官方 CLI，用起来不变（启动多约 20 ms）；输入或输出不是终端、已在包装里、包装起不来时直接运行官方 CLI。
- 面板上可遥控的卡片标「可遥控」，点开是网页终端：实时输出、快捷键（`1 2 3 4 Esc` / `← ↑ ↓ → 回车`、⇧Tab）、输入框；顶栏「成果」转到项目成果页、终端缩成「回到终端」悬浮条（手机上「成果」「适配」收在「⋯」里）；手机「适配屏宽」临时改窄（回电脑一动键盘就恢复）；手指上下滑带惯性；顶栏「回看」在终端上叠一层这段会话的对话（原生滚动、几秒内跟上最新）。
- 关闭会话：在线卡片悬停 ✕（手机左滑垃圾桶）、网页终端「关闭会话」，二次确认后 Mac 像按两下 Ctrl+C 让 CLI 退出、再关掉它的 Terminal 窗口（只在窗口只剩这一个空闲标签时关）。
- 送键只收白名单按键名；文字最多 2 万字、滤掉控制字符；日志只记按键名和字数。
- 限制：读屏只支持 Terminal.app；不经别名运行的会话只有状态、不能遥控。

## 远程：手机、其他电脑 = 完整中台
你的中继域名（如 `https://hub.example.com`）打开的就是这个中台（同一套网页，手机是窄屏排版，可加到主屏幕）。网页的接口请求和项目文件由 Service Worker 截下，经**端到端加密通道**转给 Mac 上的中台，中继只见密文。安全模型详见 SECURITY.md。
- **两道门**：① 只认配对过的设备（「远程设备」→「配对新设备」出二维码，10 分钟内有效；配对链接就是这台设备的身份，不要转发。出新链接时没人用过的旧链接作废；关掉面板链接仍有效，再开可复制或点「作废此链接」；链接被打开后 30 分钟内没输对密码就作废）；② 远程密码（只能在 Mac 本机设：`hub relay password`）。同一设备连错 5 次锁死；连续 3 天没用或满 30 天要重输。
- **远程能做**（白名单，`relay.py` 的 ALLOW_GET / ALLOW_POST）：看全部、批注标记、扫描、随手问、继续会话、在线面板开关、遥控终端、新建项目、上传、开新会话、测速。**只在 Mac 本机**：配对、撤销、设密码、清预览缓存；在 Mac 屏幕上弹窗的操作远程不给。
- **文件**：≤ 10MB 传原件；更大的图片给预览，PDF 逐页出图，其他给「取原件」（上限 300MB）。视频：超过 30MB 的，Mac 先转一份 720p 预览版（约 1.6 Mbps；页面显示进度，转好自动播，随时可「看原片」）；30MB 以内直接按片段播原片。所有远程文件边收边播。
- **预览缓存** `~/.agents/hub/preview/`：最近看过的留着；原片删了或改了马上清；30 天没看的清；超过上限（默认 5GB，`settings.json` 的 `preview_cap_gb`）先清最久没看的。本机「远程设备」面板显示用量、可清空。
- **通知**：设备上「⋯ → 开启通知」（iPhone 要先添加到主屏幕、从主屏幕打开）。内容端到端加密，中继和推送服务都看不到。
- **测速**：设备上「⋯ → 测速」，看经中继的往返和上下行速度。
- **部署**：`hub relay setup https://你的域名`（生成 Mac 通行码、按 `relay/wrangler.example.toml` 生成 `relay/wrangler.toml`）→ 把给出的哈希放进 Worker 秘密 → `hub relay deploy`（打包 web/ + relay/app/ 并部署）。改了 web/ 或 relay/app/ 要重新 deploy。配置 `~/.agents/hub/relay.json`、设备 `devices.json`（都 600），日志 `logs/remote.log`（只记操作和路径，不记内容）。

## 会话摘要（可选，默认关闭）
- 打开方式：在 `~/.agents/hub/config.json` 写 `summary` 一节，**用你自己的 API 密钥**（Anthropic / Gemini / OpenAI 兼容接口）或自写插件；没配置时后台一次模型都不调。不会用任何 agent 的订阅登录（见「硬规则」）。
- 每个会话闲置 2 小时后写一次；续聊又多了 ≥6 条消息且再次闲置满 2 小时，自动重写一次。只发用户的话、agent 的回答、改过的文件路径；不发工具输出和思考。
- 写到：正式项目 → `项目/.hub/sessions/<agent>-<编号>.md`；其他 → `~/.agents/hub/summaries/`。开关在项目页右上。用量只记 token 数：`~/.agents/hub/summary_usage.jsonl`。

## 数据在哪
- 真相在各项目文件夹（`.hub/`、AGENTS.md）和各家 agent 自己的记录里；`~/.agents/hub/index.db` 只是索引，可删可重建。
- 读的来源：Claude `~/.claude/projects/*/*.jsonl`；Codex `~/.codex/` 下的状态库与线程历史；Antigravity `~/.gemini/antigravity{,-cli}/` 下的对话库与搜索索引（细节见 `lib/hubcore/sources/`）。
- 不入库：思考过程、工具输出、子 agent、系统注入的元消息。

## 硬规则
- **不读登录凭据**：auth.json、oauth_creds.json、钥匙串一律不碰；不冒充任何官方客户端调模型。
- **中台不自行花订阅**：中台本体不在后台无人值守地运行 `claude -p` / `codex exec` 等消耗订阅额度；需要模型的中台功能（摘要）只走用户自己的 API 密钥或插件。这条只约束中台程序，用户和 agent 按需使用这些命令以各家条款为准。继续会话 = 在终端里运行官方 CLI，用户在场。
- **服务只听 127.0.0.1**，Host 必须是本机，写操作要带 `X-Hub: 1` 头。
- **开发这个技能时，agent 不读真实会话正文**：界面和解析用 `tests/fixtures.py` 的假数据调；真实数据上只看项目名和计数；出错只报结构。
- **遥控只转发用户亲手输入、点选的内容**：中台不自动回答、不自动批准。agent 不得调用 `/api/live/send`、`/api/live/screen` 去操作或读取别的 agent 的终端；开发时只对自己起的测试会话用。

## 测试
`python3 tests/test_hub.py`（76 项，全用假数据和假模型）：登记与归属、入库范围、增量、中文搜索、摘要（开关、提供方、插件）、成果发现与登记、批注、文件服务防越界、在线 agent 状态与提醒、随手问、遥控（假 agent 跑 hub run）、远程（配对、密码、会话钥匙、端到端加密互通、防重放、白名单、文件规则、测速、视频预览、预览缓存规则、网页推送）。网页推送加密核对 `tests/webpush_check.mjs` 要本机有 node。
