# -*- coding: utf-8 -*-
"""主运行循环：定时检查白名单好友的新消息，交给 AI 生成回复并发送。

安全设计：
- 只读取/回复白名单里的人，其它人一律不点开、不回复。
- 带防重复、每小时/每天次数上限、随机间隔，尽量低频像真人。
- 所有动作写入 logs/reply_audit.jsonl 审计日志。
"""
from __future__ import annotations

import asyncio
import base64
import logging
import random
import time
from typing import Any

from ai_client import AIError, AIClient
from audit_logger import AuditLogger
from browser_manager import BrowserSession, LoginError, has_any_login_material
from config_loader import enabled_friends, owner_identity
from douyin_chat import DouyinChat, DouyinPageError, FriendNotFound, MessageNotSent
from prompts import build_system_prompt, build_user_prompt, pending_text_turn, pending_image_turn
from reply_engine import decide_reply
from state_store import StateStore

logger = logging.getLogger("douyin.runner")


class LoginExpired(RuntimeError):
    pass


async def _wait(stop_event: asyncio.Event, seconds: float) -> bool:
    """等待 seconds 秒；期间被要求停止则返回 False。"""
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=seconds)
        return False
    except asyncio.TimeoutError:
        return True


async def handle_friend(
    *,
    chat: DouyinChat,
    cfg: dict[str, Any],
    friend: dict[str, Any],
    store: StateStore,
    audit: AuditLogger,
    ai: AIClient | None,
    dry_run: bool,
) -> dict[str, Any]:
    """处理一位白名单好友：按抖音号核验 -> 读消息 -> 决策 -> (AI 生成 -> 发送)。

    只有点开后接口返回的抖音号与白名单一致，才会读消息/回复；
    找不到会话按“无事发生”，核验不过按出错记录，绝不碰身份不符的人。
    """
    reply_cfg = cfg["reply"]
    cfg_name = str(friend.get("name") or "").strip()
    cfg_id = str(friend.get("douyin_id") or "").strip()
    key = cfg_id or cfg_name or "?"
    result: dict[str, Any] = {"friend": cfg_name or key, "action": "nothing", "reason": ""}

    try:
        identity = await chat.open_friend(friend, exact=bool(cfg["whitelist"].get("exact_match", True)))
    except FriendNotFound as exc:
        result.update(action="nothing", reason=f"会话里没有这位好友，跳过: {exc}")
        logger.info("[%s] %s", key, result["reason"])
        return result
    except DouyinPageError as exc:
        result.update(action="error", reason=f"打不开会话或核验未通过: {exc}")
        logger.warning("[%s] %s", key, result["reason"])
        return result

    # 日志/提示词用接口返回的真实身份：昵称优先，其次配置名，兜底用抖音号
    nickname = str((identity or {}).get("nickname") or "").strip()
    actual_id = str((identity or {}).get("unique_id") or (identity or {}).get("short_id") or "").strip()
    name = nickname or cfg_name or actual_id or key
    result["friend"] = name
    state_key = actual_id or key  # 状态按抖音号记：昵称/备注改了也不串

    try:
        messages = await chat.read_messages(limit=int(reply_cfg.get("history_messages", 8)) + int(reply_cfg.get("pending_messages", 20)))
    except Exception as exc:  # noqa: BLE001
        result.update(action="error", reason=f"读取消息失败: {exc}")
        logger.warning("[%s] %s", name, result["reason"])
        return result

    if not messages:
        result["reason"] = "没有读到消息"
        return result

    state = store.friend_state(state_key)
    if state.get("retry_not_before", 0) > time.time():
        result.update(action="nothing", reason="上次未能发送，等待后重新检查")
        return result
    if state.get("pending_send_fp"):
        result.update(action="error", reason="上一次发送结果尚未确认，暂停此联系人，避免重复发送")
        return result
    decision = decide_reply(
        friend=name,
        messages=messages,
        friend_state=state,
        reply_cfg=reply_cfg,
    )
    result["action"] = decision.action
    result["reason"] = decision.reason

    if decision.action != "reply":
        if decision.action == "skip":
            store.set(state_key, "last_replied_fp", decision.fingerprint or "__non_text__")
            logger.info("[%s] %s", name, decision.reason)
        else:
            logger.debug("[%s] %s", name, decision.reason)
        return result

    if decision.action == "reply" and not reply_cfg.get("enabled", True) and not dry_run:
        result.update(action="nothing", reason="自动回复已关闭（reply.enabled=false），仅监视不发送")
        logger.info("[%s] %s", name, result["reason"])
        return result

    kind = getattr(decision, "kind", "text") or "text"
    incoming = decision.incoming_text[:300]
    result["incoming_text"] = incoming
    result["kind"] = kind
    label = "图片消息" if kind == "image" else "消息"
    logger.info("[%s] 收到新%s需要回复: %s", name, label, incoming[:60])

    if ai is None:
        result.update(action="dry_reply", reason="未配置 AI，仅提示需要回复")
        result["reply_text"] = "（未配置 AI：这条需要人工回复）"
        audit.log({"event": "decide", **{k: v for k, v in result.items() if k != "friend"}})
        return result

    history = messages[1:]
    prompt_incoming = incoming
    if kind == "text":
        history, prompt_incoming, pending_count = pending_text_turn(messages, state.get("last_replied_fp", ""))
        result["pending_message_count"] = pending_count
        result["incoming_text"] = prompt_incoming[:1000]
        logger.info("[%s] 合并本轮 %d 条待回复文字", name, pending_count)
    system_prompt = build_system_prompt(name, cfg["prompts"])

    image_src = str(messages[0].get('img_src') or '') if kind == 'image' else ''
    if reply_cfg.get('images', {}).get('enabled', False):
        visual_turn = pending_image_turn(messages, state.get('last_replied_fp', ''))
        if visual_turn:
            history, prompt_incoming, pending_count, image_src = visual_turn
            result['pending_message_count'] = pending_count
            result['incoming_text'] = prompt_incoming[:1000]
    use_image = kind == 'image' or bool(image_src)

    # 图片消息：把最新那张图截下来，转 base64 交给视觉模型
    image_b64: str | None = None
    if use_image:
        try:
            png_bytes = await chat.capture_newest_image_png(image_src)
        except DouyinPageError as exc:
            result.update(action="error", reason=f"读取图片失败: {exc}", retry_base_seconds=3)
            audit.log({"event": "image_error", "friend": name, "reason": str(exc)})
            logger.error("[%s] %s", name, result["reason"])
            return result
        image_b64 = base64.b64encode(png_bytes).decode("ascii")

    user_prompt = build_user_prompt(
        name,
        history,
        prompt_incoming,
        cfg["prompts"],
        max_history=int(reply_cfg.get("history_messages", 8)),
        image=use_image,
    )

    started = time.time()
    try:
        reply_text = await asyncio.to_thread(
            ai.chat,
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            image_b64=image_b64,
        )
    except AIError as exc:
        result.update(action="error", reason=f"AI 生成失败: {exc}")
        audit.log({"event": "ai_error", "friend": name, "reason": str(exc)})
        logger.error("[%s] %s", name, result["reason"])
        return result
    elapsed_ms = int((time.time() - started) * 1000)

    reply_text = _finalize_reply(reply_text, int(reply_cfg.get("max_reply_chars", 200)))
    if not reply_text:
        result.update(action="error", reason="AI 返回内容为空，跳过发送")
        audit.log({"event": "empty_reply", "friend": name, "incoming": incoming[:200]})
        return result

    result["reply_text"] = reply_text
    result['used_image'] = use_image
    result["ai_model"] = (cfg["ai"].get("vision_model") or cfg['ai'].get('model', '') if use_image
                         else cfg["ai"].get("model", ""))

    if dry_run:
        result.update(action="dry_reply", reason="dry-run：只生成不发送")
        audit.log({"event": "dry_reply", **{k: v for k, v in result.items() if k != "friend"}})
        logger.info("[%s] (dry-run) 拟回复: %s", name, reply_text[:120])
        return result

    # 发送前模拟真人停顿
    delay = _random_range(reply_cfg["typing_delay_seconds"]) + _random_range(
        reply_cfg.get("extra_wait_before_reply_seconds", {"min": 3, "max": 10})
    )
    logger.info("[%s] 模拟停顿 %.1f 秒后发送……", name, delay)
    await asyncio.sleep(delay)

    # Another message or a manual reply may arrive while the model is composing.
    current = await chat.read_messages(limit=2)
    if not current or current[0].get("from_me") or (
        current[0].get("text") != messages[0].get("text")
        or current[0].get("kind") != messages[0].get("kind")
        or current[0].get("img_src") != messages[0].get("img_src")
    ):
        result.update(action="nothing", reason="生成期间聊天发生变化，重新读取后再回复")
        return result
    if await chat._right_header_name() != cfg_name:
        result.update(action="error", reason="发送前会话标题不匹配，已暂停")
        return result
    store.set(state_key, "pending_send_fp", decision.fingerprint)

    try:
        await chat.send_text(reply_text)
    except MessageNotSent as exc:
        store.update(state_key, pending_send_fp="", retry_not_before=time.time() + 60,
            last_send_error=str(exc))
        result.update(action="error", reason=f"未触发发送: {exc}")
        audit.log({"event": "not_sent", "friend": name, "reason": str(exc)})
        return result
    except DouyinPageError as exc:
        result.update(action="error", reason=f"发送失败: {exc}")
        audit.log({
            "event": "send_error", "friend": name, "incoming": incoming[:200],
            "reply": reply_text[:200], "reason": str(exc),
        })
        logger.error("[%s] %s", name, result["reason"])
        return result

    store.update(
        state_key,
        pending_send_fp="",
        last_replied_fp=decision.fingerprint,
        last_replied_at=time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        last_reply_text=reply_text[:200],
    )
    replied_at = list(state.get("replied_at", []))
    replied_at.append(time.strftime("%Y-%m-%dT%H:%M:%S%z"))
    store.set(state_key, "replied_at", replied_at[-100:])

    result.update(action="replied", reason="已回复", elapsed_ms=elapsed_ms)
    audit.log({"event": "replied", **result})
    logger.info("[%s] 已回复: %s", name, reply_text[:120])
    return result


def _finalize_reply(text: str, max_chars: int) -> str:
    text = text.strip()
    if not text:
        return ""
    if len(text) > max_chars:
        cut = text[:max_chars]
        for punct in "。！？!?…；;":
            idx = cut.rfind(punct)
            if idx >= max_chars * 0.5:
                cut = cut[: idx + 1]
                break
        text = cut
    return text.strip()


def _random_range(sec: dict[str, Any]) -> float:
    lo = float(sec.get("min", 1))
    hi = float(sec.get("max", lo + 1))
    if hi <= lo:
        return lo
    return random.uniform(lo, hi)


async def process_friends(
    *,
    chat: DouyinChat,
    cfg: dict[str, Any],
    store: StateStore,
    audit: AuditLogger,
    ai: AIClient | None,
    dry_run: bool,
) -> dict[str, int]:
    friends = enabled_friends(cfg)
    random.shuffle(friends)
    stats = {"replied": 0, "dry": 0, "error": 0, "nothing": 0}
    for index, friend in enumerate(friends):
        out = await handle_friend(
            chat=chat, cfg=cfg, friend=friend, store=store,
            audit=audit, ai=ai, dry_run=dry_run,
        )
        key = out.get("action")
        if key == "replied":
            stats["replied"] += 1
        elif key == "dry_reply":
            stats["dry"] += 1
        elif key == "error":
            stats["error"] += 1
        else:
            stats["nothing"] += 1

        if index < len(friends) - 1:
            await asyncio.sleep(random.uniform(2, 6))
    return stats


async def check_login(chat: DouyinChat) -> None:
    for attempt in (1, 2):
        state = await chat.login_state()
        if state == "ok":
            return
        if state == "risk":
            raise LoginExpired("页面出现安全验证，机器人已停止（请人工处理后再启动）")
        # unknown / login_required：可能是页面还没加载完，刷新一次再判断一次
        if attempt == 1:
            try:
                await chat.page.reload(wait_until="domcontentloaded")
                await chat.page.wait_for_timeout(3000)
            except Exception:
                pass
    raise LoginExpired("登录态失效：请重新导出抖音 Cookie 更新 state/cookies.json 后重启机器人")


async def run_forever(
    cfg: dict[str, Any],
    *,
    once: bool = False,
    dry_run: bool = False,
    no_ai: bool = False,
    stop_event: asyncio.Event | None = None,
) -> int:
    stop_event = stop_event or asyncio.Event()
    audit = AuditLogger(cfg["log"]["audit_file"])

    if not has_any_login_material(cfg):
        logger.error("还没有登录凭证：请先看 README 的「登录抖音」章节，准备好 cookies.json 或先运行 --login-qr")
        return 2

    ai: AIClient | None = None
    if not no_ai:
        try:
            ai = AIClient(cfg)
        except AIError as exc:
            if dry_run:
                logger.warning("AI 配置暂不可用（%s），dry-run 将只提示需要回复、不生成内容", exc)
            else:
                logger.error("AI 配置有问题：%s", exc)
                return 2

    store = StateStore("state/replied_state.json")
    session = BrowserSession(cfg)
    try:
        await session.start()
        chat = DouyinChat(session.page, timeout_ms=int(cfg["account"].get("page_timeout_ms", 15000)), owner_id=owner_identity(cfg)[1])
        await chat.goto_chat()
        await check_login(chat)
        logger.info("已登录抖音网页版，开始监视白名单好友……")
        warmup = int(cfg["poll"].get("startup_warmup_seconds", 0))
        if warmup > 0:
            logger.info("启动预热 %s 秒……", warmup)
            if not await _wait(stop_event, warmup):
                logger.info("收到停止信号，正在退出……")
                return 0

        cycle = 0
        consecutive_errors = 0
        while True:
            cycle += 1
            if cycle % int(cfg["poll"].get("reload_every_cycles", 8)) == 0:
                try:
                    await session.page.reload(wait_until="domcontentloaded")
                    await chat.page.wait_for_timeout(2000)
                    await check_login(chat)
                except LoginExpired:
                    raise
                except Exception as exc:  # noqa: BLE001
                    logger.warning("定时刷新页面失败：%s", exc)

            try:
                stats = await process_friends(
                    chat=chat, cfg=cfg, store=store, audit=audit, ai=ai, dry_run=dry_run,
                )
                if stats.get("error", 0) > 0:
                    consecutive_errors += 1
                else:
                    consecutive_errors = 0
                logger.info(
                    "第 %d 轮完成：已回复 %d，dry-run %d，跳过/无事 %d，出错 %d",
                    cycle, stats["replied"], stats["dry"], stats["nothing"], stats["error"],
                )
            except Exception as exc:  # noqa: BLE001
                logger.exception("第 %d 轮处理出错：%s", cycle, exc)
                consecutive_errors += 1
                stats = {"replied": 0, "dry": 0, "error": 1, "nothing": 0}
                try:
                    saved = await chat.save_failure_artifacts(cfg["log"]["screenshot_dir"], f"cycle{cycle}")
                    if saved:
                        logger.warning("已保存故障现场：%s", ", ".join(saved))
                except Exception:
                    pass

            if once:
                logger.info("单轮模式（--once）结束。")
                return 0

            # 出错后多休息一会儿，避免反复撞同一个错误/反复调 AI
            extra = 180 if stats.get("error", 0) > 0 else 0
            wait_seconds = _random_range(cfg["poll"]) + extra
            logger.debug("休息 %.0f 秒后进入下一轮……", wait_seconds)
            if not await _wait(stop_event, wait_seconds):
                logger.info("收到停止信号，正在退出……")
                return 0

            # 连续失败保护：连续多轮出错就长暂停，避免被风控或反复撞同一错误
            risk_cfg = cfg["risk"]
            pause_after = int(risk_cfg.get("consecutive_failures_to_pause", 0))
            if pause_after > 0 and consecutive_errors >= pause_after:
                pause_minutes = int(risk_cfg.get("pause_minutes_on_captcha", 30)) or 30
                logger.warning("已连续 %d 轮出错，暂停 %d 分钟再继续……", consecutive_errors, pause_minutes)
                if not await _wait(stop_event, pause_minutes * 60):
                    logger.info("收到停止信号，正在退出……")
                    return 0
                consecutive_errors = 0

            if cycle % int(risk_cfg.get("recheck_login_every_cycles", 12)) == 0:
                try:
                    await check_login(chat)
                except LoginExpired as exc:
                    logger.error("登录态复查失败：%s", exc)
                    return 3
    except LoginExpired as exc:
        logger.error("%s", exc)
        return 3
    except LoginError as exc:
        logger.error("%s", exc)
        return 2
    except Exception as exc:  # noqa: BLE001
        logger.exception("机器人异常退出：%s", exc)
        try:
            if session.page is not None:
                saved = await DouyinChat(session.page).save_failure_artifacts(
                    cfg["log"]["screenshot_dir"], "fatal"
                )
                if saved:
                    logger.warning("已保存故障现场：%s", ", ".join(saved))
        except Exception:
            pass
        return 1
    finally:
        await session.stop()
