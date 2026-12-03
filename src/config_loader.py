# -*- coding: utf-8 -*-
"""配置加载与校验：读取 config/config.json，缺失字段用内置默认值补齐。"""
from __future__ import annotations

import json
import threading
from copy import deepcopy
from pathlib import Path
from typing import Any

_LOCK = threading.Lock()
_CACHE: dict[str, dict[str, Any]] = {}

DEFAULTS: dict[str, Any] = {
    "account": {
        "chat_url": "https://www.douyin.com/chat",
        "storage_state": "state/douyin_storage.json",
        "cookies_file": "state/cookies.json",
        "headless": True,
        "locale": "zh-CN",
        "page_timeout_ms": 15000,
        "login_timeout_seconds": 300,
    },
    "owner": {
        "_说明": "你自己的抖音号（可选但建议填）。填了之后机器人能识别「点开会话时抖音误把本人当对方返回」的情况，不会把你的号当成好友来回复。",
        "douyin_id": "",
        "nickname": "",
    },
    "whitelist": {"friends": [], "exact_match": True},
    "ai": {
        "base_url": "https://api.deepseek.com/v1",
        "api_key": "",
        "model": "deepseek-chat",
        "temperature": 1.0,
        "max_tokens": 300,
        "timeout_seconds": 90,
        "max_retries": 2,
        "vision_model": "",
    },
    "reply": {
        "enabled": True,
        "max_reply_chars": 200,
        "history_messages": 8,
        "typing_delay_seconds": {"min": 2, "max": 7},
        "max_per_friend_per_hour": 30,
        "max_per_friend_per_day": 100,
        "skip_non_text": True,
        "extra_wait_before_reply_seconds": {"min": 3, "max": 10},
        "images": {"enabled": True, "policy": "vision"},
    },
    "poll": {
        "cycle_min_seconds": 15,
        "cycle_max_seconds": 35,
        "reload_every_cycles": 10,
        "startup_warmup_seconds": 5,
    },
    "prompts": {
        "system_prompt": "",
        "user_template": "",
        "image_user_template": "",
    },
    "log": {
        "audit_file": "logs/reply_audit.jsonl",
        "runtime_file": "logs/runtime.log",
        "screenshot_dir": "logs/screenshots",
    },
    "risk": {
        "consecutive_failures_to_pause": 6,
        "pause_minutes_on_captcha": 30,
        "recheck_login_every_cycles": 12,
    },
}


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def load_config(config_path: str | Path) -> dict[str, Any]:
    path = Path(config_path)
    if not path.exists():
        raise FileNotFoundError(f"找不到配置文件: {path}")

    raw = path.read_bytes()
    data: dict[str, Any] | None = None
    for enc in ("utf-8", "utf-8-sig", "utf-16", "utf-16-le", "utf-16-be"):
        try:
            data = json.loads(raw.decode(enc))
            break
        except Exception:
            continue
    if data is None:
        raise ValueError(f"config 不是合法 JSON: {path}")

    cfg = _deep_merge(DEFAULTS, data)
    validate_config(cfg)
    return cfg


def validate_config(cfg: dict[str, Any]) -> None:
    friends = [f for f in cfg.get("whitelist", {}).get("friends", []) if f.get("enabled", True)]
    if not friends and cfg.get("reply", {}).get("enabled", True) and cfg.get("reply", {}).get("scope") != "all_incoming_private":
        raise ValueError("白名单为空：请在 config.json 的 whitelist.friends 里至少填一位好友（填对方抖音号 douyin_id，建议再填聊天页显示的名字 name）")
    owner_nick, owner_id = owner_identity(cfg)
    if owner_id:
        for friend in friends:
            _fname, _fid = friend_identity(friend)
            if _fid and _fid == owner_id:
                raise ValueError(
                    f"owner.douyin_id（{owner_id}，你自己的抖音号）和 whitelist 里「{_fname or _fid}」重复："
                    "不能把自己加进白名单，否则机器人会尝试回复你自己"
                )
    if not str(cfg["ai"]["api_key"]).strip() or "在这里填" in str(cfg["ai"]["api_key"]):
        raise ValueError("还没填 AI 的 API 密钥：请修改 config.json 里 ai.api_key（默认是 DeepSeek）")
    if not str(cfg["ai"]["base_url"]).strip():
        raise ValueError("ai.base_url 不能为空")


# 抖音号在配置里可能出现的字段名（身份以此为准，昵称/备注可随时变）
ID_FIELD_ALIASES = ("douyin_id", "unique_id", "author_id", "account")


def friend_identity(friend: dict[str, Any]) -> tuple[str, str]:
    """从配置项里取出 (聊天页显示名 name, 抖音号 douyin_id)。"""
    name = str(friend.get("name") or "").strip()
    douyin_id = ""
    for key in ID_FIELD_ALIASES:
        value = friend.get(key)
        if value is not None and str(value).strip():
            douyin_id = str(value).strip()
            break
    return name, douyin_id


def enabled_friends(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """返回启用的白名单好友：{name, douyin_id}。name 可为空串，身份以 douyin_id 为准。"""
    out: list[dict[str, Any]] = []
    for f in cfg.get("whitelist", {}).get("friends", []):
        if not f.get("enabled", True):
            continue
        name, douyin_id = friend_identity(f)
        if not name and not douyin_id:
            continue
        out.append({"name": name, "douyin_id": douyin_id, "enabled": True})
    return out


def owner_identity(cfg: dict[str, Any]) -> tuple[str, str]:
    """返回 (自己的昵称, 自己的抖音号)。

    owner 段存“你自己”的抖音号：点会话时抖音偶尔会把本人误当对方返回，
    机器人用它与拉取到的身份比对，识别出“拉到的是本人”并跳过/改用右侧标题重试。
    """
    owner = cfg.get("owner") or {}
    nickname = str(owner.get("nickname") or "").strip()
    douyin_id = ""
    for key in ID_FIELD_ALIASES:
        value = owner.get(key)
        if value is not None and str(value).strip():
            douyin_id = str(value).strip()
            break
    return nickname, douyin_id
