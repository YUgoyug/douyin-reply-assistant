# -*- coding: utf-8 -*-
"""提示词组装：把聊天记录整理成给 AI 的上下文。纯逻辑、便于测试。"""
from __future__ import annotations

from typing import Any
from reply_engine import message_kind
from state_store import msg_fingerprint

DEFAULT_SYSTEM = '你帮助账号主人回复与{friend}的私信。自然口语化，具体回应问题；被问身份时如实说明是AI助手，不冒充本人，不编造模型名称。'

DEFAULT_USER_TEMPLATE = (
    "以下是和「{friend}」的抖音私信最近聊天记录（越靠后越新）：\n"
    "{history}\n\n"
    "现在对方刚发来这条消息：\n{last_message}\n\n"
    "请直接用一句自然的回复接这句话。"
)

# 对方发图时：文字说明里不写图片内容，图片会作为附件一起发给视觉模型
DEFAULT_IMAGE_USER_TEMPLATE = (
    "以下是和「{friend}」的抖音私信最近聊天记录（越靠后越新）：\n"
    "{history}\n\n"
    "现在对方刚发来一张图片（图片内容请直接看附件）。\n"
    "请像真人朋友一样，用一句自然的口语回复这张图（可以说你看到了什么、"
    "接住对方的梗或情绪，不要评价图片清晰度，不要问『这是什么图』）。"
)

IMAGE_PLACEHOLDER = "[图片]"

def pending_image_turn(messages: list[dict[str, Any]], stop_fingerprint: str = ''):
    """Attach the newest image in this unanswered turn, including following questions."""
    pending = []
    image_src = ''
    for message in messages:
        kind = message_kind(message)
        if message.get('from_me') or kind not in ('text', 'image'):
            break
        text = message_text(message)
        source = str(message.get('img_src') or '')
        fingerprint = msg_fingerprint(f'__image__|{source}') if kind == 'image' else msg_fingerprint(text)
        if stop_fingerprint and fingerprint == stop_fingerprint:
            break
        if kind == 'image' and not image_src:
            image_src = source
        pending.append(text if kind == 'text' else '[图片]')
    if not image_src:
        return None
    count = len(pending)
    return messages[count:], '\n'.join(reversed(pending)), count, image_src


def pending_text_turn(messages: list[dict[str, Any]], stop_fingerprint: str = "") -> tuple[list[dict[str, Any]], str, int]:
    """Separate the latest consecutive unanswered text messages from older history."""
    pending = []
    for message in messages:
        if message.get("from_me") or message_kind(message) != "text":
            break
        text = message_text(message)
        if stop_fingerprint and msg_fingerprint(text) == stop_fingerprint:
            break
        pending.append(text)
    if not pending:
        return messages[1:], message_text(messages[0]) if messages else "", min(len(messages), 1)
    count = len(pending)
    return messages[count:], "\n".join(reversed(pending)), count


def message_text(m: dict[str, Any]) -> str:
    """取一条消息用于展示的文字：图片消息显示为 [图片]。"""
    text = str(m.get("text", "")).strip()
    kind = str(m.get("kind") or "")
    if (not text) and kind == "image":
        return IMAGE_PLACEHOLDER
    return text


def normalize_history(messages: list[dict[str, Any]], max_items: int = 8) -> list[dict[str, Any]]:
    """messages 最新在前，转成时间正序，截取最近 max_items 条有内容的（文字或图片）。"""
    ordered = []
    for m in reversed(messages):
        if str(m.get("text", "")).strip() or str(m.get("kind") or "") == "image":
            ordered.append(m)
    return ordered[-max_items:]


def format_history(messages: list[dict[str, Any]]) -> str:
    lines = []
    for m in messages:
        who = "对方" if not m.get("from_me") else "我"
        text = message_text(m).replace("\n", " ")
        lines.append(f"{who}：{text}")
    return "\n".join(lines) if lines else "（没有更多历史记录）"


def build_system_prompt(friend: str, cfg_prompts: dict[str, Any]) -> str:
    template = cfg_prompts.get("system_prompt") or DEFAULT_SYSTEM
    return template.format(friend=friend)


def build_user_prompt(
    friend: str,
    messages: list[dict[str, Any]],
    last_message: str,
    cfg_prompts: dict[str, Any],
    max_history: int = 8,
    *,
    image: bool = False,
) -> str:
    if image:
        template = cfg_prompts.get("image_user_template") or DEFAULT_IMAGE_USER_TEMPLATE
    else:
        template = cfg_prompts.get("user_template") or DEFAULT_USER_TEMPLATE
    history = format_history(normalize_history(messages, max_history))
    return template.format(friend=friend, history=history, last_message=last_message)
