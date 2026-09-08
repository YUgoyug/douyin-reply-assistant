# 抖音「白名单好友」AI 自动回复机器人（v0）

一个跑在你自己 Linux 服务器上的小机器人：**只回复你在白名单里填的好友**，其它人一律不碰。
参考了 GitHub 上 heibox-comment-bot、xhhRobot 等社区项目的思路，但平台操作是针对抖音网页版私信写的。

> ⚠️ 重要：抖音没有开放「个人私信自动回复」的官方接口。
> 这个机器人是用浏览器模拟真人操作网页版抖音（和社区同类项目做法一致），
> 因此抖音改版、风控都可能导致它某天失效，极端情况下账号可能被风控。
> 请只在信任的好友上、低频使用，不要用于陌生人或营销场景。
> 用它产生的任何后果由使用者自己承担。

---

## 它做了什么

机器人平时挂机在服务器上，每轮做这几件事：

1. **只点开白名单好友的会话**，逐个检查有没有新消息；
2. 点开后用抖音接口返回的**抖音号（douyin_id）核验身份**，对不上就跳过，绝不读取、绝不回复；
3. 最新一条如果是**对方发的新消息**，就交给 AI 生成一句口语化回复并自动发送；
4. 每个好友都有**防重复、每小时/每天条数上限**，两个好友之间、每一轮之间都有随机间隔，尽量低频像真人；
5. 每轮循环、每次回复、每次出错都写日志，出错时自动截图 + 存网页源码留证据。

支持的消息类型：

| 对方发来 | 行为 | 说明 |
|---|---|---|
| 文字 | ✅ AI 回复文字 | 默认支持 |
| 图片 | ✅ AI “看图”后回复文字 | 网页版能截到图的图片消息，交给视觉模型识别后回一句 |
| 语音 / 部分表情包 / 卡片等 | ⏭️ 默认跳过 | 网页版只显示「暂不支持该消息类型」占位，看不到真实内容，默认跳过且记为已处理，避免反复打扰 |

> 机器人的**回复一律是纯文字**：它不会发图片、表情包，也不能替你去抢红包、点卡片。

---

## 项目结构

```
douyin-friend-ai-bot/
├── config/config.example.json   # 配置示例：复制成 config/config.json 后填写
├── src/                         # 源码
│   ├── main.py                  # 命令行入口（所有命令都从这进）
│   ├── runner.py                # 主循环：定时轮询 → 决策 → 调 AI → 发送
│   ├── douyin_chat.py           # 抖音网页版页面操作（点会话/读消息/发消息/截图片）
│   ├── selectors.py             # 抖音页面元素选择器（改版时先改这里）
│   ├── browser_manager.py       # 浏览器与登录态管理（Cookie / 扫码）
│   ├── config_loader.py         # 读取并校验 config.json，缺项自动补默认值
│   ├── reply_engine.py          # 纯逻辑：判断一条消息要不要回
│   ├── prompts.py               # 提示词组装（人设 / 聊天上下文 / 看图模板）
│   ├── ai_client.py             # 调 AI（OpenAI 兼容接口，文字 + 视觉模型）
│   ├── state_store.py           # 已处理消息指纹（防重复回复）
│   ├── audit_logger.py          # 审计日志：每次动作落一条 JSONL
│   └── runtime_log.py           # 运行日志（控制台 + 滚动文件）
├── deploy/douyin-friend-ai-bot.service   # systemd 开机自启示例
├── scripts/setup_ubuntu.sh               # Ubuntu/Debian 一键准备脚本
├── requirements.txt            # Python 依赖（playwright、httpx）
├── state/                      # 运行后自动生成：登录态/已回复记录（别提交）
└── logs/                       # 运行后自动生成：日志/审计/故障截图（别提交）
```

---

## 运行环境

- **系统**：Ubuntu / Debian 服务器（有桌面环境的 Windows/macOS 也能先本地试跑）
- **Python**：3.9+（开发时用 3.12）
- **依赖**：`playwright` + `httpx`，另需 Playwright 专用的 Chromium（脚本会自动装）
- **AI 服务**：任意 **OpenAI 兼容**的对话接口（默认 DeepSeek），文字回复用一个模型，图片回复可另配一个视觉模型

---

## 快速开始（6 步）

1. 电脑浏览器登录抖音网页版，导出并导入 Cookie（只做一次）
2. 复制 `config/config.example.json` 为 `config/config.json`，填 AI 密钥、自己的抖音号、白名单好友
3. 先在电脑上本地验证：登录、会话、AI 都通（可选但强烈建议）
4. 把项目传到 Linux 服务器
5. 服务器上一键准备（`bash scripts/setup_ubuntu.sh`）
6. 安装 systemd 开机自启，收工

---

### 第 1 步：导出并导入抖音 Cookie

> Cookie 等于你的登录凭证，会过期；过期后重新导一次覆盖即可。**别把 Cookie 发给任何人、别传公开仓库。**

1. 用 Chrome / Edge 打开并登录 `https://www.douyin.com`，进一次私信页，确认能看到会话列表；
2. 装浏览器扩展 **Cookie-Editor**（应用商店搜名字），在抖音页面上点它的图标 → **Export** → **Export as JSON**，会复制一段 JSON；
3. 在电脑上把内容存成 `cookies.json`（内容是一个 `[...]` 数组）；
4. 在项目目录执行导入命令（自动转换并写入 `state/cookies.json`）：

```bash
python src/main.py --import-cookie cookies.json
```

> 如果服务器是无头环境（没有浏览器界面），扫码登录不方便，**推荐就用 Cookie 这种方式**：在电脑导入后，把 `state/cookies.json` 一起传到服务器即可。
>
> 另外也支持扫码登录一次并保存登录态：在**带图形界面的电脑**上运行
> `python src/main.py --login-qr`，用手机抖音 App 扫码，登录态会存到 `state/douyin_storage.json`。
> 程序启动时优先用 `douyin_storage.json`，没有才读 `cookies.json`。

---

### 第 2 步：填写配置文件

```bash
cp config/config.example.json config/config.json
```

完整字段说明见下文「配置文件详解」。最核心的四处：

**① AI 密钥**（默认接 DeepSeek，其它 OpenAI 兼容服务只改这三项）：

```json
"ai": {
  "base_url": "https://api.deepseek.com/v1",
  "api_key": "sk-你的密钥",
  "model": "deepseek-chat",
  "vision_model": "GLM-4.5V"
}
```

- 只回文字可用不到 `vision_model`；想**回复图片**就填一个支持图片输入的视觉模型名
- 换服务示例：硅基流动 `https://api.siliconflow.cn/v1`、Kimi `https://api.moonshot.cn/v1`、通义 `https://dashscope.aliyuncs.com/compatible-mode/v1`

**② 你自己的抖音号（owner，可选但建议填）**：

```json
"owner": {
  "douyin_id": "你自己的抖音号",
  "nickname": "你自己的昵称（可留空）"
}
```

用来识别「点开会话时抖音偶尔把本人误当对方返回」的情况：填了之后机器人会跳过自己、改用右侧标题重新找真正的对方，绝不会把你当成好友回复；`--discover-friends` 的结果里也不会混进你自己。

**③ 白名单好友（以抖音号为准）**：

```json
"whitelist": {
  "friends": [
    { "name": "张三（聊天页显示名）", "douyin_id": "1234567890", "enabled": true },
    { "douyin_id": "9876543210", "enabled": true }
  ]
}
```

- `douyin_id` = 对方抖音号，**身份以此为准**：对方改昵称/备注都不影响匹配，机器人每次点开会话都会核验，对不上绝不回复
- `name` = 抖音聊天页左侧会话列表显示的名字/备注，只用来「快速定位」会话，**可留空**（留空时机器人按抖音号逐个核对最近会话）
- `enabled: false` 的好友会被忽略，不用删
- **不能把自己（owner）加进白名单**，配置校验会直接报错

不知道对方抖音号？运行只读命令，机器人会逐个点开最近会话打印「显示名 + 抖音号」：

```bash
python src/main.py --discover-friends
```

**④ 回复频率与节奏**（可按需改，默认值如下）：

```json
"reply": {
  "max_per_friend_per_hour": 30,
  "max_per_friend_per_day": 100
},
"poll": {
  "cycle_min_seconds": 15,
  "cycle_max_seconds": 35
}
```

含义：每个好友**每小时最多回 30 条、每天最多回 100 条**；主循环每轮间隔 **15–35 秒随机**。

> 关于回复速度：这是「低频像真人」的设计，不是即时聊天。一个好友发来消息后，
> 到机器人真正发出回复，大约要经过：检测到（最长一轮间隔 15–35 秒）→ AI 生成（一般几秒）
> → 模拟打字停顿（默认 2–7 秒 + 额外 3–10 秒）→ 发出。**如果嫌慢，可以把
> `poll.cycle_min/max_seconds` 调小、把 `typing_delay_seconds` / `extra_wait_before_reply_seconds`
> 调小**；但别调太激进，太频繁容易被抖音风控。

---

### 第 3 步：本地先验证（可选但强烈建议）

按顺序跑，看到预期输出再上服务器：

```bash
# 1) 登录是否有效
python src/main.py --check-login

# 2) 当前会话列表（核对白名单里 name 写没写对）
python src/main.py --list-conversations

# 3) 抓每个会话的抖音号（用于填 whitelist，只读）
python src/main.py --discover-friends

# 4) 试 AI：用当前配置生成一句回复（不发送）
python src/main.py --test-ai "在吗"

# 5) 整链路演练：真读消息、真调 AI，但只打印"拟回复"，不发送
python src/main.py --dry-run --once
```

日志里看到 `(dry-run) 拟回复: ...` 说明整条链路通了。确认没问题后，再真正跑单轮试试：

```bash
python src/main.py --once
```

> 加 `--no-ai` 可以不调 AI（配合 `--dry-run` 只看它会不会点开会话、读消息）。

---

### 第 4 步：传到 Linux 服务器

在你电脑的项目文件夹里执行（把用户名和服务器 IP 换成你的；也可用 scp 代替 rsync）：

```bash
rsync -av --exclude '.venv' --exclude 'state' --exclude 'logs' ./ 用户名@服务器IP:/opt/douyin-ai-bot/
```

然后把两个「私人文件」也传上去：

```bash
scp config/config.json     用户名@服务器IP:/opt/douyin-ai-bot/config/
scp state/cookies.json     用户名@服务器IP:/opt/douyin-ai-bot/state/
```

> 目录不一定要叫 `/opt/douyin-ai-bot`，但下面命令和 systemd 服务文件里默认都按这个路径写，改了要同步改。

---

### 第 5 步：服务器上一键准备（Ubuntu/Debian）

登录服务器，执行：

```bash
cd /opt/douyin-ai-bot
bash scripts/setup_ubuntu.sh
```

脚本会自动：
1. 安装系统依赖（python3、venv、pip 等）
2. 建好 `.venv` 虚拟环境并安装 `requirements.txt`
3. 下载 Playwright 专用 Chromium（装到 `ms-playwright/`）
4. 若还没有 `config/config.json`，从示例复制一份

然后先手动确认一遍（都在服务器项目目录执行）：

```bash
PLAYWRIGHT_BROWSERS_PATH=/opt/douyin-ai-bot/ms-playwright .venv/bin/python src/main.py --check-login
PLAYWRIGHT_BROWSERS_PATH=/opt/douyin-ai-bot/ms-playwright .venv/bin/python src/main.py --dry-run --once
```

---

### 第 6 步：安装开机自启服务

```bash
cd /opt/douyin-ai-bot
sudo cp deploy/douyin-friend-ai-bot.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now douyin-friend-ai-bot
```

查看状态 / 日志 / 停止 / 重启：

```bash
sudo systemctl status douyin-friend-ai-bot
sudo journalctl -u douyin-friend-ai-bot -f
sudo systemctl stop douyin-friend-ai-bot
sudo systemctl restart douyin-friend-ai-bot
```

> 服务文件里默认以 `/opt/douyin-ai-bot/.venv/bin/python` 启动，并设置了
> `PLAYWRIGHT_BROWSERS_PATH`，路径不同记得改 `deploy/douyin-friend-ai-bot.service`。

---

## 配置文件详解（config.json 全字段）

以下为 `config/config.example.json` 的完整结构。所有字段都有默认值兜底：**可以不写的项会按默认值补**，
但白名单至少得填一位好友、`ai.api_key` 必须填真实密钥（填「在这里填…」这种占位符会被当成没填）。

> 下面代码块里的 `//` 是讲解注释，**不是合法 JSON**——改配置请直接编辑 `config/config.example.json` 复制出来的 `config/config.json`，不要整段粘贴这段。

```jsonc
{
  "account": {                      // 浏览器与登录
    "chat_url": "https://www.douyin.com/chat",
    "storage_state": "state/douyin_storage.json",  // 扫码登录态（可选）
    "cookies_file": "state/cookies.json",          // Cookie-Editor 导入的文件
    "headless": true,               // 无头模式；本地调试可改 false 看浏览器
    "locale": "zh-CN",
    "page_timeout_ms": 15000,       // 单次页面操作超时
    "login_timeout_seconds": 300    // --login-qr 等扫码的最长时间
  },

  "whitelist": {                    // 只回复这里的人
    "friends": [
      { "name": "张三", "douyin_id": "1234567890", "enabled": true },
      { "douyin_id": "9876543210", "enabled": true }
    ],
    "exact_match": true             // 按 name 定位会话时是否要求全名精确匹配
  },

  "owner": {                        // 你自己的抖音号（可选但建议填）
    "douyin_id": "",                //   填了可避免把你自己当好友
    "nickname": ""
  },

  "ai": {                           // OpenAI 兼容接口
    "base_url": "https://api.deepseek.com/v1",
    "api_key": "",
    "model": "deepseek-chat",       // 文字回复用的模型
    "vision_model": "GLM-4.5V",     // 图片回复用的视觉模型（可留空=复用 model）
    "temperature": 1.0,
    "max_tokens": 300,
    "timeout_seconds": 90,          // 单次 AI 请求超时
    "max_retries": 2                // 429/5xx/超时自动重试次数
  },

  "reply": {
    "enabled": true,                // false = 只监视、一律不自动发送
    "max_reply_chars": 200,         // 回复最长字符数（超出按句子截断）
    "history_messages": 8,          // 喂给 AI 的聊天上下文条数
    "typing_delay_seconds": { "min": 2, "max": 7 },   // 发送前模拟打字停顿
    "extra_wait_before_reply_seconds": { "min": 3, "max": 10 },  // 额外的随机停顿
    "max_per_friend_per_hour": 30,  // 每个好友每小时最多回复条数
    "max_per_friend_per_day": 100,  // 每个好友每天最多回复条数
    "skip_non_text": true,          // 语音/不支持的卡片等：true=跳过并记为已处理
    "images": {
      "enabled": true,              // false = 图片消息不回
      "policy": "vision"            // "vision"=截图交给视觉模型回；"skip"=一律跳过
    }
  },

  "poll": {                         // 主循环节奏
    "cycle_min_seconds": 15,        // 每轮间隔下限
    "cycle_max_seconds": 35,        // 每轮间隔上限（随机取）
    "reload_every_cycles": 10,      // 每 N 轮刷新一次页面防掉线
    "startup_warmup_seconds": 5     // 启动后先等几秒再开跑
  },

  "prompts": {                      // AI 人设与模板（可整段替换）
    "system_prompt": "你是{friend}的现实朋友……",   // 支持 {friend} 占位
    "user_template": "和【{friend}】抖音私信聊天记录……{history}……{last_message}……",
    "image_user_template": "下面是好友{friend}发送的图片……{history}……"
  },

  "log": {
    "audit_file": "logs/reply_audit.jsonl",     // 审计：每条动作一行
    "runtime_file": "logs/runtime.log",         // 运行日志（2MB 滚动 ×3）
    "screenshot_dir": "logs/screenshots"        // 故障截图/源码/会话列表
  },

  "risk": {                         // 自我保护
    "consecutive_failures_to_pause": 6,   // 连续出错 N 轮就长暂停
    "pause_minutes_on_captcha": 30,       // 长暂停分钟数（如遇到安全验证）
    "recheck_login_every_cycles": 12      // 每 N 轮复查一次登录是否还有效
  }
}
```

### 提示词模板的占位符

| 占位符 | 含义 |
|---|---|
| `{friend}` | 对方当前显示名（昵称优先） |
| `{history}` | 最近聊天上下文（自动整理成「我/对方：…」正序文本） |
| `{last_message}` | 对方刚发来的那条消息（图片消息时是占位说明，图片本体另行附给视觉模型） |

图片消息走 `image_user_template`，并把截图作为图片附件一起发给 `vision_model`；
文字消息走 `user_template`，用 `model`。

---

## 回复决策逻辑（一条消息来，机器人怎么判断）

对每个白名单好友，机器人点开会话后按最新一条消息决策：

1. **最新一条是自己发的** → 不回复，等对方先说话；
2. **图片消息** → 若 `reply.images.enabled=false` 不回复；`policy="skip"` 跳过并记为已处理；
   `policy="vision"` 则截图交给视觉模型，生成一句文字回复；
3. **语音 / 网页版不支持的卡片等**（文本是「暂不支持该消息类型」之类占位）→
   `skip_non_text=true` 跳过并记为已处理（默认），避免每轮都去打扰；
4. **文字消息** → 用消息指纹去重：同一句话处理过就不再回；再检查频率上限，
   没超就交给 AI 生成回复；
5. 生成后若 `max_reply_chars` 超长按句子截断；发送前随机停顿几秒模拟真人；
   发送后写审计日志并更新该好友的已处理指纹和回复时间。

身份安全：点开会话后，会用抖音接口返回的抖音号和白名单比对——`name` 只是「定位用」，
**抖音号对不上就整轮跳过**（`FriendMismatch`），不读取消息、不生成、不发送。
填了 `owner.douyin_id` 时，还会额外识别「抖音把本人当对方返回」的情况并自我纠正。

---

## 常用命令速查

| 命令 | 作用 |
|---|---|
| `python src/main.py --import-cookie cookies.json` | 导入 Cookie-Editor JSON 到 `state/cookies.json` |
| `python src/main.py --login-qr` | 扫码登录一次并保存登录态（需图形界面） |
| `python src/main.py --check-login` | 只检查登录是否有效 |
| `python src/main.py --list-conversations` | 打印当前会话列表 |
| `python src/main.py --discover-friends` | 逐个点开会话，打印抖音号/名字（只读，填白名单用） |
| `python src/main.py --test-ai "在吗"` | 试 AI 生成一句回复（不发送） |
| `python src/main.py --dry-run --once` | 整链路演练：读消息 + 调 AI，只打印拟回复 |
| `python src/main.py --once` | 真正跑一轮就退出 |
| `python src/main.py` | 持续运行（前台，Ctrl+C 停止） |
| `python src/main.py --config 其它路径.json` | 指定配置文件（默认 `config/config.json`） |

附加开关：`--no-ai`（不调 AI）、`--dry-run`（演练，不真正发送）。

---

## 日常维护

- **改配置后重启**：`sudo systemctl restart douyin-friend-ai-bot`
- **Cookie 过期后**：电脑重新导出 → `python src/main.py --import-cookie cookies.json` →
  把 `state/cookies.json` 覆盖到服务器 → 重启服务
- **看机器人今天回了谁**：`tail -n 20 logs/reply_audit.jsonl`
- **改人设话术**：直接改 `config.json` 里 `prompts.system_prompt`
- **长期不用就停掉**：`sudo systemctl stop douyin-friend-ai-bot`

---

## 出问题怎么办

机器人出错时会自动把**当前页面截图 + 网页源码 + 会话列表**存到 `logs/screenshots/`。
先看这些文件，通常能直接判断是不是抖音改版了。

- **`--check-login` 说登录无效 / 提示安全验证** → 重新导出 Cookie 覆盖后重试；
  遇到「安全验证」字样，机器人会按 `risk.pause_minutes_on_captcha` 暂停后重试，仍不行就人工处理。
- **提示「找不到好友 / 核验未通过」** → 用 `--discover-friends` 核对对方的抖音号与显示名，
  确认 `config.json` 里 `whitelist.friends` 的 `douyin_id` 填对；
  只给 `douyin_id` 时，对方必须**最近发过私信**（机器人只在会话列表前 40 行内找）。
- **提示页面结构变了 / 找不到输入框 / 找不到消息** → 大概率抖音改版：
  - 打开最近一张截图对照，检查 `src/selectors.py` 里的选择器是否还匹配；
  - 页面元素选择器全部集中在 `src/selectors.py` 一个文件，改这里即可，不用动其它代码。
- **提示「AI 接口鉴权失败（HTTP 401/403）」** → `ai.api_key` 填错或服务不兼容。
- **图片不回 / 提示找不到图片** → 网页版没截到图片元素（可能抖音改版）；或把
  `reply.images.policy` 改成 `"skip"` 让图片一律跳过。
- **回复太慢** → 见上文「关于回复速度」，调小 poll 间隔和模拟停顿即可。

---

## 隐私与安全（请务必遵守）

- `config/config.json`、`state/`（Cookie、登录态、已回复记录）、`logs/`（聊天内容审计）
  都属于**私人数据**：不要提交到公开仓库、不要发给任何人。
  项目自带 `.gitignore` 已默认忽略它们。
- 示例配置文件 `config.example.json` 里**只放占位符**，请勿把自己的抖音号、昵称、API 密钥写进去再外发。
- 机器人只回复白名单好友，但仍建议低频、小范围使用；长期高频自动化有账号风控风险。

---

## 免责声明

本项目仅供学习与个人使用。抖音平台规则可能禁止或限制自动化操作，请自行评估风险；
使用本程序产生的一切后果（含账号风控、封禁等）与作者无关。
`v0` 是给懂一点电脑、愿意自己动手的人准备的测试版本，请务必先在小范围验证。
