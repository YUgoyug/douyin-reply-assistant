# 抖音私信 AI 回复助手（Windows 扩展版）

基于 [crazyants/douyin-robot](https://github.com/crazyants/douyin-robot) 修改，起始提交 `b8eef83c3db7dcb4534f6ce6de93e3b092416403`。保留原作者来源及 [原始说明](README.upstream.md)。本扩展版的安装与运行以本文件为准。

公开准备时上游没有 LICENSE，本版本不擅自为上游代码添加许可证。请通过 GitHub Fork 保留派生关系；需要其他再分发或商用授权时请向原作者确认。

## 功能和范围

- 仅回应一对一会话的新消息，包括非好友；排除群聊和无法确认身份的会话，不主动开启聊天
- 合并连续文字消息，支持图片识别和图片后的追问
- 防重复发送、失败重试、联系人回复限额；支持启停及手机控制页面
- 口语化、适度玩梗；最后一句不加中文句号，被问身份时如实说明
- 默认关闭自动回复；首次运行需要登录、配置模型并建立历史消息基线

使用 Playwright 操作抖音网页，页面改版、登录失效或验证码会影响运行。本项目不包含个人登录态、模型账号、网关程序、聊天数据或可直接使用的远程入口。处理消息时会把必要的对话及图片发给配置的模型服务。

## Windows 本地安装

建议 Python 3.12、PowerShell，并保证磁盘有足够空间。以下命令在项目根目录运行：

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m playwright install chromium
Copy-Item config/config.example.json config/config.json
New-Item -ItemType Directory -Force state,logs | Out-Null
```

编辑 `config/config.json`：填写 `ai.base_url`、`ai.api_key`、`ai.model`，以及自己的 `owner.douyin_id`。图片功能需要支持视觉的模型，必要时填写 `ai.vision_model`。此处密钥属于你选定的模型接口或本地网关，不是 ChatGPT 登录密码。

如果使用已自行配置好的本地 OpenClaw 网关，可以将 base_url 设为 `http://127.0.0.1:18789/v1`，填写该网关的凭证和实际支持的模型标识。本仓库不安装网关，也不提供账号授权；不能只下载源码就获得 ChatGPT 订阅访问能力。普通 OpenAI 兼容接口也可用于自动回复核心。

先保持 `reply.enabled=false`：

```powershell
.\.venv\Scripts\python.exe src/main.py --login-qr
.\.venv\Scripts\python.exe src/main.py --check-login
.\.venv\Scripts\python.exe src/main.py --test-ai "你好"
.\.venv\Scripts\python.exe src/all_private.py --baseline
```

基线只登记当前可见会话与已存在消息，不发送消息。检查 `state/all-private-status.json` 为 `baseline` 且 `errors=0` 后再开启；有错误时先解决身份核验或登录问题，不要忽略错误直接启动。基线应在首次配置时建立，不要为了处理漏回消息反复重建。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\start-auto.ps1
# 需要暂停时：
powershell -NoProfile -ExecutionPolicy Bypass -File .\stop-auto.ps1
```

启动脚本会启用自动回复。查看 `state/all-private-status.json` 和 `logs/auto-replies.log` 了解状态。浏览器临时目录默认在 `state/browser-temp`；可在启动前设置环境变量 `DOUYIN_BROWSER_TEMP` 到空间充足的磁盘。

## 手机控制（可选、试验功能）

手机页面支持暂停、开启、图片开关和补充回复偏好。服务仅监听 `127.0.0.1:18990`，使用随机密码和受限接口。当前手机“开启”按钮依赖本机 `127.0.0.1:18789` 网关在线；其他模型接口可以通过电脑端启动脚本使用。新用户需单独配置 HTTPS 隧道，不能直接把 localhost 地址填到手机里。

附带 `start-phone-control.ps1`、`stop-phone-control.ps1` 使用 Windows OpenSSH 和 localhost.run 临时隧道。启动前必须按 [服务方主机指纹说明](https://localhost.run/docs/security) 独立核对主机密钥，将验证后的 known_hosts 记录保存为 `state/phone-tunnel-known-hosts`。脚本还会比对预设指纹；不匹配时应检查服务方轮换公告，不要关闭校验。

启动后查看 `private-output/手机控制入口.txt` 和二维码。该目录含控制密码，仅保存在本机。临时地址可能随时变化，旧地址会出现 `no tunnel`；它不适合依赖固定网址的长期无人值守控制。

程序运行依赖承载电脑保持开机联网。上传 GitHub 只是分享源码，不会让机器人自动在云端运行。

## 检查

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s src -p "test_*.py"
```

测试使用虚构联系人和临时数据，不向真实抖音会话发送消息。自动回复涉及页面和网络，离线测试通过不代表每个账号和每次网页更新均可用。全私信轮询器使用 Windows 文件锁，本扩展版未验证 Linux 部署；原仓库的 Linux 服务脚本不适用于此入口。
