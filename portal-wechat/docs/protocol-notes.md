# iLink 协议笔记（参照版本钉死）

- 参照：`@tencent-weixin/openclaw-weixin` **2.4.10**，MIT 许可，腾讯官方发布。
  - tarball：https://registry.npmjs.org/@tencent-weixin/openclaw-weixin/-/openclaw-weixin-2.4.10.tgz
  - integrity：`sha512-qCN7rFtBK5BO/i5YGEJLdpC/8WQrm0dtPlQ0xNxku4RSyzGaRsiBoLVheU5hgpoOIBvfc5pUwKTktMbROLcIVg==`（2026-12-12 下载核对一致）
- `bin/wxintake.py` 是独立重写：只借鉴协议事实（端点、字段、头、加密方式），未复制代码。
- 升级参照版本：先 diff 新旧 tarball 的 `src/api`、`src/auth/login-qr.ts`、`src/cdn`、`src/media`，经用户同意再改。

## 协议事实（来自参照源码）

| 项 | 值 |
|---|---|
| 网关 | `https://ilinkai.weixin.qq.com`（登录确认后可能返回别的 `baseurl`） |
| CDN | `https://novac2c.cdn.weixin.qq.com/c2c`，优先用消息里的 `full_url` |
| 公共头 | `iLink-App-Id: bot`；`iLink-App-ClientVersion: (maj<<16)|(min<<8)|patch`（2.4.10 → 132106） |
| 鉴权头 | `AuthorizationType: ilink_bot_token`、`Authorization: Bearer <token>`、`X-WECHAT-UIN: base64(随机 uint32 十进制串)` |
| 登录 | `POST ilink/bot/get_bot_qrcode?bot_type=3` → `GET ilink/bot/get_qrcode_status?qrcode=…`（长轮询，状态 wait/scaned/need_verifycode/expired/scaned_but_redirect/binded_redirect/confirmed） |
| 收消息 | `POST ilink/bot/getupdates` `{get_updates_buf, base_info}`，长轮询约 35 秒，服务端可用 `longpolling_timeout_ms` 调整 |
| 回复 | `POST ilink/bot/sendmessage`，`message_type=2`、`message_state=2`，需带对方最近一条消息的 `context_token` |
| 上下线 | `ilink/bot/msg/notifystart` / `notifystop` |
| 凭据失效 | `errcode` 或 `ret` = **-14**，官方插件暂停 1 小时 |
| 条目类型 | 1 文本 / 2 图片 / 3 语音 / 4 文件 / 5 视频（另有 11、12 为工具调用，入站不会出现） |
| 加密 | AES-128-ECB + PKCS7。图片优先用 `image_item.aeskey`（hex）；其余用 `media.aes_key`：base64 解出 16 字节原始密钥，或 32 个 hex 字符 |
| 语音 | `voice_item.encode_type`（6=silk）、`playtime`、`text`（微信服务端转文字） |
| 文件 | `file_item.file_name`、`md5`、`len` 可用于完整性校验 |
| 引用 | `ref_msg.title` / `ref_msg.message_item` |
| 大小 | 插件下载上限 100MB（`WEIXIN_MEDIA_MAX_BYTES`）；实测能收 470.6MB（2026-12-20），服务端上限未知 |
| 分段下载 | CDN 支持 `Range`（206 + `Content-Range`），不需要登录凭据；链接隔约 28 小时仍有效。单条连接 0.4–0.5 MB/s 且下几分钟会被断开，4 条 1.3、8 条 1.95 MB/s |

## 本机实现选择

- 解密：系统 `/usr/bin/openssl`（LibreSSL）`enc -d -aes-128-ecb`；二维码：系统 CoreImage（`bin/qr.swift`）；凭据：`/usr/bin/security`，经 stdin 写入，不进进程参数。
- 零第三方依赖。外连只允许 `*.weixin.qq.com`，代码里硬性检查。
