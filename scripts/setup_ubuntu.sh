#!/usr/bin/env bash
# 抖音白名单好友 AI 自动回复机器人 —— Ubuntu/Debian 一键准备脚本
# 用法：bash scripts/setup_ubuntu.sh
set -euo pipefail

APP_DIR="${1:-/opt/douyin-ai-bot}"
echo "==> 目标目录：$APP_DIR"

# 1. 系统依赖（Playwright Chromium 需要）
echo "==> 安装系统依赖……"
sudo apt-get update
sudo apt-get install -y python3 python3-venv python3-pip curl unzip

# 2. 把项目复制到目标目录（如果还不是在这个目录运行）
if [[ "$(pwd)" != "$APP_DIR" ]]; then
  sudo mkdir -p "$APP_DIR"
  sudo cp -r ./* "$APP_DIR/" || true
  # 让当前用户拥有文件，方便之后不用 sudo 建虚拟环境、编辑配置
  sudo chown -R "$(id -u):$(id -g)" "$APP_DIR"
  cd "$APP_DIR"
fi

# 3. Python 虚拟环境 + 依赖
echo "==> 创建 Python 虚拟环境……"
if [[ ! -d .venv ]]; then
  python3 -m venv .venv
fi
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt

# 4. 下载 Chromium 浏览器（Playwright 专用）
echo "==> 下载浏览器……"
PLAYWRIGHT_BROWSERS_PATH="$APP_DIR/ms-playwright" .venv/bin/python -m playwright install chromium
PLAYWRIGHT_BROWSERS_PATH="$APP_DIR/ms-playwright" .venv/bin/python -m playwright install-deps chromium || true

# 5. 准备配置文件
if [[ ! -f config/config.json ]]; then
  cp config/config.example.json config/config.json
  echo "==> 已生成 config/config.json，请编辑填入："
  echo "    1) ai.api_key（DeepSeek 密钥）"
  echo "    2) whitelist.friends 里换成你抖音好友的名字"
  echo "    3) account.cookies_file 指向你上传的 Cookie 文件（见 README）"
fi

echo
echo "全部准备好。接下来："
echo "  1) 编辑 $APP_DIR/config/config.json"
echo "  2) 把电脑导出的 Cookie JSON 放到 $APP_DIR/state/cookies.json"
echo "  3) 先演练：cd $APP_DIR && .venv/bin/python src/main.py --check-login"
echo "  4) 安装服务：sudo cp deploy/douyin-friend-ai-bot.service /etc/systemd/system/"
echo "     sudo systemctl daemon-reload && sudo systemctl enable --now douyin-friend-ai-bot"
