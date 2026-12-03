# -*- coding: utf-8 -*-
"""抖音网页版私信页的浏览器操作封装（基于 Playwright）。

所有“怎么点页面”的细节都在这一个文件里，选择器集中在 selectors.py。
抖音改版导致失效时，优先更新 selectors.py，必要时再改这里。
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import time
from pathlib import Path
from typing import Any

from playwright.async_api import Locator, Page

from selectors import (
    CHAT_OPEN_MARKERS,
    CHAT_URL,
    CONVERSATION_ITEM,
    CONVERSATION_ITEM_FALLBACKS,
    CONVERSATION_TITLES,
    FROM_ME_MARKER,
    LOGIN_MARKERS,
    LOGIN_REQUIRED_MARKERS,
    MESSAGE_BOXES,
    MESSAGE_CONTENT,
    MESSAGE_INPUTS,
    MESSAGE_LIST,
    RISK_MARKERS,
    SEARCH_INPUTS,
    SEARCH_RESULT_ITEMS,
    SEND_BUTTONS,
    SEND_FAILURE_MARKERS,
)

logger = logging.getLogger("douyin.chat")

# 只给 douyin_id、没给名字时的逐行核对范围：只扫列表前若干行，够覆盖“刚发来新消息”的好友
_SCAN_ROW_LIMIT = 40


class DouyinPageError(RuntimeError):
    pass


class MessageNotSent(DouyinPageError):
    """Failure before any send action; distinct from uncertain delivery."""
    pass


class FriendNotFound(DouyinPageError):
    """会话列表/搜索里找不到这位白名单好友（可能对方还没发过私信）。"""


class FriendMismatch(DouyinPageError):
    """点开会话后抖音号核验不匹配；按安全规则不读取、不回复。"""


def _css_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')

def display_name_key(value: str) -> str:
    """HTML renders ordinary spaces as NBSP in some conversation titles."""
    return str(value or '').replace('\u00a0', ' ').strip()


async def first_visible(page: Page, selectors: tuple[str, ...], timeout_ms: int = 15000) -> Locator:
    # Try every already-visible variant before waiting on absent variants.
    for selector in selectors:
        locator = page.locator(selector).first
        try:
            if await locator.is_visible():
                return locator
        except Exception:
            continue
    per = max(400, timeout_ms // max(1, len(selectors)))
    for selector in selectors:
        locator = page.locator(selector).first
        try:
            await locator.wait_for(state="visible", timeout=per)
            return locator
        except Exception:
            continue
    raise DouyinPageError(f"页面上找不到可用元素，已依次尝试: {', '.join(selectors)}")


async def _any_visible(page: Page, selectors: tuple[str, ...], timeout_ms: int = 2500) -> bool:
    per = max(300, timeout_ms // max(1, len(selectors)))
    for selector in selectors:
        locator = page.locator(selector).first
        try:
            if await locator.count() and await locator.is_visible():
                return True
            if timeout_ms <= 0:
                continue
            await locator.wait_for(state="visible", timeout=per)
            return True
        except Exception:
            continue
    return False


# 消息正文开头可能出现的时间/日期分隔行（抖音会把它们插在气泡上方），去掉以免污染正文
_TIME_LABEL_RE = re.compile(
    r"^(刚刚|昨天|今天|\d+分钟前|\d+小时前|\d+天前|"
    r"\d{1,2}:\d{2}|\d{2}[/-]\d{2}([/-]\d{2,4})?|\d{1,2}月\d{1,2}日)$"
)


def _clean_message_text(raw: object) -> str:
    lines = [ln.strip() for ln in str(raw or "").splitlines()]
    while lines and _TIME_LABEL_RE.match(lines[0]):
        lines.pop(0)
    return "\n".join(lines).strip()


def _extract_user_payloads(payload: Any) -> list[dict[str, Any]]:
    """Keep every returned identity; batched responses can end with a different user."""
    found: list[dict[str, Any]] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if "sec_uid" in node and (
                "unique_id" in node or "short_id" in node or "nickname" in node
            ):
                found.append(node)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(payload)
    return found


class DouyinChat:
    def __init__(self, page: Page, timeout_ms: int = 15000, owner_id: str = "") -> None:
        self.page = page
        self.timeout_ms = timeout_ms
        # 登录者本人的抖音号（可选）：用于识别“抖音误把本人当对方返回”
        self.owner_id = str(owner_id or "").strip()
        self._user_info_events: list[dict[str, Any]] = []
        self._install_user_info_hook()

    def _install_user_info_hook(self) -> None:
        """监听抖音 user/info 接口，捕获“当前打开会话”的对方身份（抖音号等）。"""
        async def _on_response(resp: Any) -> None:
            try:
                url = resp.url or ""
                if not any(path in url for path in (
                    "/aweme/v1/web/im/user/info/",
                    "/aweme/v1/web/user/profile/other/",
                    "/aweme/v1/web/user/profile/scene/",
                )):
                    return
                if resp.status != 200:
                    return
                body = await resp.text()
                data = json.loads(body)
                self._user_info_events.extend(_extract_user_payloads(data))
                self._user_info_events = self._user_info_events[-512:]
            except Exception:  # noqa: BLE001 监听失败只影响身份核验，不影响主流程
                pass

        self.page.on("response", _on_response)

    # ── 登录状态 ──────────────────────────────────────────────
    async def login_state(self, *, fast: bool = False) -> str:
        # Poll current state without waiting for absent login/risk dialogs.
        # Initial load and uncertain states retain the full settling checks.
        if not fast:
            try:
                await self.page.wait_for_timeout(800)
            except Exception:
                return 'unknown'
        probe_timeout = 0 if fast else 1500
        if await _any_visible(self.page, RISK_MARKERS, probe_timeout):
            return "risk"
        if await _any_visible(self.page, LOGIN_REQUIRED_MARKERS, probe_timeout):
            return "login_required"
        if await _any_visible(self.page, LOGIN_MARKERS, probe_timeout):
            return "ok"
        # 兜底：会话列表/搜索框出现就算已登录
        try:
            count = await self.page.locator(CONVERSATION_ITEM).count()
            if count == 0:
                count = await self.page.locator(CONVERSATION_ITEM_FALLBACKS[0]).count()
            if count > 0:
                return "ok"
        except Exception:
            pass
        return "unknown"

    async def goto_chat(self) -> None:
        await self.page.goto(CHAT_URL, wait_until="domcontentloaded", timeout=self.timeout_ms * 2)
        await self.page.wait_for_timeout(2000)

    # ── 会话列表 ──────────────────────────────────────────────
    async def list_conversations(self) -> list[dict[str, Any]]:
        """返回左侧会话列表：[{index, title, row_text}]"""
        row_selectors = [CONVERSATION_ITEM, *CONVERSATION_ITEM_FALLBACKS]
        result = await self.page.evaluate(
            r"""([rowSelectors, titleSelectors]) => {
                // 逐个候选选择器尝试，取第一个“有可见行”的；不能做并集，否则行内子元素会被当成会话
                let rows = [];
                for (const sel of rowSelectors) {
                    const cand = [...document.querySelectorAll(sel)];
                    const visible = cand.filter(row => row.offsetParent !== null);
                    if (visible.length) { rows = visible; break; }
                }
                const out = [];
                rows.forEach((row, index) => {
                    const box = row.getBoundingClientRect();
                    if (box.width === 0 && box.height === 0) return;
                    let title = "";
                    for (const sel of titleSelectors) {
                        const el = row.querySelector(sel);
                        if (el && el.innerText && el.innerText.trim()) {
                            title = el.innerText.trim().split("\n")[0].trim();
                            break;
                        }
                    }
                    if (!title) {
                        const lines = (row.innerText || "").split("\n").map(s => s.trim()).filter(Boolean);
                        title = lines[0] || "";
                    }
                    const conversationIcon = !!row.querySelector('[class*="commonConversationIcon"]');
                    const personAvatar = !!row.querySelector('[class*="commonIMAvataravatarContainer"] .semi-avatar');
                    const unread = !!row.querySelector('[class*="ConversationItemUnReadCount"]');
                    const previewNode = row.cloneNode(true);
                    for (const sel of titleSelectors) previewNode.querySelectorAll(sel).forEach(el => el.remove());
                    previewNode.querySelectorAll('[class*="ConversationItemUnReadCount"]').forEach(el => el.remove());
                    out.push({index, title, row_text: (row.innerText || "").trim(),
                        has_unread: unread, preview: (previewNode.textContent || '').trim(),
                        private_candidate: personAvatar && !conversationIcon,
                        group_or_system: conversationIcon});
                });
                return out;
            }""",
            [row_selectors, list(CONVERSATION_TITLES)],
        )
        return result or []

    async def _open_row(self, row_locator: Locator) -> None:
        try:
            await row_locator.scroll_into_view_if_needed(timeout=3000)
        except Exception:
            pass
        await row_locator.click(timeout=5000)

    async def open_conversation(self, name: str, exact: bool = True) -> bool:
        """在左侧会话列表里按标题精确点开某个会话；找不到返回 False。"""
        rows = self.page.locator(CONVERSATION_ITEM)
        if await rows.count() == 0:
            rows = self.page.locator(CONVERSATION_ITEM_FALLBACKS[0])
        deadline = asyncio.get_running_loop().time() + self.timeout_ms / 1000
        while True:
            for index in range(await rows.count()):
                row = rows.nth(index)
                try:
                    if not await row.is_visible():
                        continue
                    text = (await row.inner_text()).strip()
                    first_line = text.splitlines()[0].strip() if text else ""
                except Exception:
                    continue
                # 行内文字 = 名字 + 最近一条消息预览，精确匹配时只比第一行（名字）
                hit = (first_line == name) if exact else (name in text)
                if hit:
                    await self._open_row(row)
                    return True
            if asyncio.get_running_loop().time() >= deadline:
                return False
            await self.page.wait_for_timeout(800)

    async def _search_and_open(self, name: str) -> bool:
        """用聊天页搜索框找人并点“发消息”，兼容新版聊天页。"""
        search = await first_visible(self.page, SEARCH_INPUTS, self.timeout_ms)
        try:
            await search.fill("")
        except Exception:
            await search.click()
        await self.page.wait_for_timeout(400)
        await search.fill(name)
        await self.page.wait_for_timeout(1600)

        items_sel = ",".join(SEARCH_RESULT_ITEMS)
        item_count = await self.page.locator(items_sel).count()
        for index in range(min(item_count, 8)):
            item = self.page.locator(items_sel).nth(index)
            try:
                if not await item.is_visible():
                    continue
                text = (await item.inner_text()).strip()
                if name not in text:
                    continue
                # 优先点“发消息 / 发私信”按钮
                for btn_text in ("发消息", "发私信"):
                    btn = item.locator(f"text={btn_text}").first
                    try:
                        if await btn.count() and await btn.is_visible():
                            await btn.click(timeout=3000)
                            return True
                    except Exception:
                        continue
                await item.click(timeout=3000)
                return True
            except Exception:
                continue
        return False

    async def open_friend(self, friend: dict[str, Any], exact: bool = True) -> dict[str, Any]:
        """点开白名单好友会话，并用对方抖音号(douyin_id)核验身份。

        返回核验通过的对方身份 {uid, sec_uid, unique_id, short_id, nickname}。
        - 列表里找不到会话 → FriendNotFound（调用方可当作“无事发生”）
        - 点开后抖音号对不上 → FriendMismatch（绝不读取/回复）

        name 只是“定位会话用的显示名”；身份一律以接口返回的抖音号为准，
        名字/备注改了、或没填名字时，会按抖音号逐个核验最近几个会话来找。
        """
        name = str(friend.get("name") or "").strip()
        douyin_id = str(friend.get("douyin_id") or "").strip()
        label = douyin_id or name or "?"

        # 1) 候选行：优先按“聊天页显示的名字”精确定位；名字没填/没命中但有抖音号时，按抖音号逐行核验
        candidates: list[Locator] = []
        if name:
            candidates = await self._rows_by_title(name, exact=exact)
        if not candidates and douyin_id:
            candidates = (await self._iter_rows())[:_SCAN_ROW_LIMIT]

        if candidates:
            tried: list[str] = []
            for row in candidates:
                row_title = ""
                try:
                    text = (await row.inner_text()).strip()
                    row_title = text.splitlines()[0].strip() if text else ""
                except Exception:
                    pass
                mark = len(self._user_info_events)
                try:
                    await self._open_row(row)
                    await self._confirm_open(name or label)
                except DouyinPageError as exc:
                    tried.append(str(exc)[:100])
                    continue
                user = await self._identity_after_open(mark, timeout_ms=1000 if douyin_id else 5000)
                ok, why = await self._identity_ok(user, name=name, douyin_id=douyin_id)
                if not ok:
                    # 点击“已在打开”的会话时抖音可能返回的是本人，而非对方；
                    # 改用“昵称与右侧标题一致”的对方身份再核验一次
                    header = (await self._right_header_name()).strip() or name or row_title
                    alt = await self._partner_for_header(header)
                    if alt is not None:
                        ok, why = await self._identity_ok(alt, name=name, douyin_id=douyin_id)
                        if ok:
                            return alt
                if ok:
                    return user
                tried.append(why)
            raise FriendMismatch(
                f"点开好友「{label}」后抖音号核验未通过，已跳过（不读取、不回复）。"
                + ("；".join(tried[-3:]) if tried else "")
            )

        # 2) 列表里没有、但给了名字：退回搜索框找人（点开后仍会核验抖音号）
        if name:
            search_mark = len(self._user_info_events)
            if await self._search_and_open(name):
                await self._confirm_open(name)
                user = await self._identity_after_open(search_mark, timeout_ms=5000)
                ok, why = await self._identity_ok(user, name=name, douyin_id=douyin_id)
                if not ok:
                    alt = await self._partner_for_header(name)
                    if alt is not None:
                        ok, why = await self._identity_ok(alt, name=name, douyin_id=douyin_id)
                        if ok:
                            return alt
                if ok:
                    return user
                raise FriendMismatch(
                    f"搜索点开「{name}」后抖音号核验未通过（{why}），已跳过（不读取、不回复）"
                )

        raise FriendNotFound(
            f"找不到好友「{label}」的会话：确认对方给你发过私信，"
            "或先运行 python src/main.py --discover-friends 查看对方的抖音号/名字"
        )

    def _newest_user(self) -> dict[str, Any] | None:
        return self._user_info_events[-1] if self._user_info_events else None

    async def _identity_after_open(self, mark: int, timeout_ms: int = 6000) -> dict[str, Any] | None:
        """点击会话后等待新到的 user/info 身份；超时返回 None（通常是点开了已在打开的会话）。"""
        deadline = asyncio.get_running_loop().time() + timeout_ms / 1000
        while len(self._user_info_events) <= mark:
            if asyncio.get_running_loop().time() >= deadline:
                return None
            await self.page.wait_for_timeout(300)
        return self._user_info_events[-1]

    async def _identity_from_header(self, expected: str) -> dict[str, Any] | None:
        """没等到新接口时的兜底：右侧标题与期望一致，且最近捕获的身份对得上，才沿用。"""
        if not expected:
            return None
        header = (await self._right_header_name()).strip()
        if not header or header != expected:
            return None
        cached = self._newest_user()
        if cached and str(cached.get("nickname") or "").strip() == header:
            return cached
        return None

    async def _partner_for_header(self, header: str) -> dict[str, Any] | None:
        """在已捕获的 user/info 里找昵称与右侧标题一致的最近一条身份（即当前会话的对方）。

        抖音在“重复点击已打开的会话”时可能返回登录者本人而不是对方，
        因此核验身份时先用它兜底，避免把本人误当成白名单好友。
        """
        if not header:
            return None
        matches = [user for user in self._user_info_events
                   if display_name_key(user.get('nickname')) == display_name_key(header)]
        accounts = {str(user.get('unique_id') or user.get('short_id') or '') for user in matches}
        if len(accounts) == 1 and '' not in accounts:
            return matches[-1]
        return None

    def _is_self(self, user: dict[str, Any] | None) -> bool:
        """判断接口返回的身份是不是登录者本人（抖音偶尔会把本人误当成会话对方返回）。"""
        if not user or not self.owner_id:
            return False
        actual = str(user.get("unique_id") or user.get("short_id") or "").strip()
        return bool(actual) and actual == self.owner_id

    async def _identity_ok(
        self, user: dict[str, Any] | None, *, name: str, douyin_id: str
    ) -> tuple[bool, str]:
        """核验身份：配了抖音号就以抖音号为准；没配（旧配置）退回名字核验。"""
        if not user:
            return False, "没能捕获到该会话的抖音号信息"
        shown = str(user.get("nickname") or "").strip()
        actual = str(user.get("unique_id") or user.get("short_id") or "").strip()
        if self._is_self(user):
            return False, (
                f"拉到的是本人（{shown}，抖音号 {actual}）：抖音把会话主人当成了对方，"
                "需用右侧标题重新识别真正的对方"
            )
        if douyin_id:
            if actual and actual == douyin_id:
                return True, ""
            return False, (
                f"该会话是「{shown}」（抖音号 {actual or '未知'}），"
                f"与白名单抖音号 {douyin_id} 不一致"
            )
        if name and display_name_key(shown) == display_name_key(name):
            return True, ""
        header = await self._right_header_name()
        if name and header == name:
            return True, ""
        return False, (
            f"名字核验不符：右侧标题是「{header or shown or '未知'}」，"
            f"白名单名字是「{name or '未填'}」"
        )

    async def _iter_rows(self) -> list[Locator]:
        """返回左侧会话列表里所有可见行（按页面顺序）。"""
        rows = self.page.locator(CONVERSATION_ITEM)
        if await rows.count() == 0:
            rows = self.page.locator(CONVERSATION_ITEM_FALLBACKS[0])
        out: list[Locator] = []
        for index in range(await rows.count()):
            row = rows.nth(index)
            try:
                if await row.is_visible():
                    out.append(row)
            except Exception:
                continue
        return out

    async def _rows_by_title(self, name: str, exact: bool = True) -> list[Locator]:
        """返回标题和给定名字匹配的会话行（可能有多个同名）。"""
        matched: list[Locator] = []
        for row in await self._iter_rows():
            try:
                text = (await row.inner_text()).strip()
                first_line = text.splitlines()[0].strip() if text else ""
            except Exception:
                continue
            hit = (first_line == name) if exact else (name in text)
            if hit:
                matched.append(row)
        return matched

    async def _right_header_name(self) -> str:
        """读取右侧聊天面板顶部的对方名字（读不到返回空串）。"""
        for selector in (
            '[class*="RightPanelHeadertitle"]',
            '[class*="rightPanelHeadertitle"]',
            '[class*="chatHeaderTitle"]',
            '[class*="ChatHeader"] [class*="title"]',
        ):
            try:
                loc = self.page.locator(selector).first
                if await loc.count() and await loc.is_visible():
                    text = (await loc.inner_text()).strip()
                    if text:
                        return text.splitlines()[0].strip()
            except Exception:
                continue
        return ""

    async def discover_conversation_ids(self, limit: int = 60) -> list[dict[str, Any]]:
        """逐个点开最近会话，抓每个会话对方的抖音号，用于填写白名单（只读，不发消息）。"""
        results: list[dict[str, Any]] = []
        rows = (await self._iter_rows())[:limit]
        for index, row in enumerate(rows):
            row_title = ""
            try:
                text = (await row.inner_text()).strip()
                row_title = text.splitlines()[0].strip() if text else ""
            except Exception:
                pass
            mark = len(self._user_info_events)
            user: dict[str, Any] | None = None
            try:
                await self._open_row(row)
                await self._confirm_open(row_title or f"会话{index + 1}")
                user = await self._identity_after_open(mark, timeout_ms=5000)
            except Exception:
                user = None
            # 点击“已在打开”的会话时抖音可能返回本人：用右侧标题关联的对方身份校正
            header = (await self._right_header_name()).strip() or row_title
            if user is None or self._is_self(user):
                alt = await self._partner_for_header(header)
                if alt is not None and not self._is_self(alt):
                    user = alt
            elif header and str(user.get("nickname") or "").strip() != header:
                alt = await self._partner_for_header(header)
                if alt is not None and not self._is_self(alt):
                    user = alt
            note = ""
            if user is None:
                note = "未能捕获身份"
            elif self._is_self(user):
                note = "抖音返回了本人，且未能从已捕获信息找到对方；建议手动重试该会话"
            is_self = bool(user) and self._is_self(user)
            results.append({
                "index": index,
                "title": row_title,
                "douyin_id": str(user.get("unique_id") or user.get("short_id") or "") if user and not is_self else "",
                "uid": str(user.get("uid") or "") if user and not is_self else "",
                "sec_uid": str(user.get("sec_uid") or "") if user and not is_self else "",
                "nickname": str(user.get("nickname") or "") if user and not is_self else "",
                "note": note,
            })
            await self.page.wait_for_timeout(600)
        return results

    async def _confirm_open(self, name: str, timeout_ms: int | None = None) -> None:
        timeout = timeout_ms or self.timeout_ms
        deadline = asyncio.get_running_loop().time() + timeout / 1000
        while True:
            if await self._chat_open(name):
                await self.page.wait_for_timeout(800)
                return
            if asyncio.get_running_loop().time() >= deadline:
                raise DouyinPageError(f"点开「{name}」后未能确认聊天面板已打开")
            await self.page.wait_for_timeout(500)

    async def _chat_open(self, name: str) -> bool:
        if await _any_visible(self.page, CHAT_OPEN_MARKERS, 800):
            return True
        try:
            editor = await first_visible(self.page, MESSAGE_INPUTS, 800)
            if await editor.count() and await editor.is_visible():
                return True
        except Exception:
            pass
        return False

    # ── 读取消息（最新在前） ───────────────────────────────────
    async def read_messages(self, limit: int = 20) -> list[dict[str, Any]]:
        """读取当前已打开会话的消息（最新在前）。

        抖音网页版这个版本的气泡没有 data-index，且 DOM 顺序在不同时刻可能
        “新的在上”或“新的在下”，不能直接信 DOM 顺序。这里改用气泡在页面里
        的垂直位置排序（越靠下越新），并用“气泡在中线左边/右边”判断是谁发的。

        图片消息（网页版能显示成 <img>）会标成 kind=image；为控制体积，只给
        最新那条带 img_src，历史图片统一只记 kind，方便随后截图发给视觉模型。
        """
        list_sel = ",".join(MESSAGE_LIST)
        box_sel = ",".join(MESSAGE_BOXES)
        data = await self.page.evaluate(
            r"""([listSel, boxSel, contentSel]) => {
                const list = document.querySelector(listSel);
                if (!list) return [];
                const lr = list.getBoundingClientRect();
                const centerX = lr.x + lr.width / 2;
                const out = [];
                list.querySelectorAll(boxSel).forEach(box => {
                    const br = box.getBoundingClientRect();
                    if (br.width === 0 && br.height === 0) return;
                    const content = box.querySelector(contentSel) || box;
                    const cr = content.getBoundingClientRect();
                    let mine = false;
                    if (cr.width > 0 && cr.width < lr.width * 0.8) {
                        mine = (cr.x + cr.width / 2) > centerX;
                    } else {
                        const img = box.querySelector('img');
                        if (img) {
                            const ir = img.getBoundingClientRect();
                            mine = ir.x > centerX;
                        }
                    }
                    // 找“真图片”消息：聊天图片带 MessageItemImage 类，或 data:image 内嵌；
                    // 头像也会是 <img>，要排除（头像一般 36x36、地址含 avatar）
                    let imgEl = null;
                    for (const im of box.querySelectorAll('img')) {
                        const cls = (im.className && String(im.className)) || '';
                        const sr = (im.currentSrc || im.src || '');
                        const r = im.getBoundingClientRect();
                        const isAvatar = sr.indexOf('avatar') >= 0 ||
                            (sr.indexOf('data:image') < 0 && r.width <= 40 && r.height <= 40);
                        if (cls.indexOf('MessageItemImage') >= 0 ||
                            (sr.indexOf('data:image') >= 0 && !isAvatar)) {
                            imgEl = im;
                            break;
                        }
                    }
                    out.push({
                        from_me: mine,
                        is_user_bubble: !!box.querySelector(contentSel),
                        y: br.y,
                        has_image: !!imgEl,
                        img_src: imgEl ? (imgEl.currentSrc || imgEl.src || '') : '',
                        text: (content.innerText || '').replace(/\u200b/gi, '').trim()
                    });
                });
                // 垂直位置越往下越新：先按 y 升序（旧→新），再反转成最新在前
                out.sort((a, b) => a.y - b.y);
                out.reverse();
                // 只保留最新一条的 img_src，历史图片不用带原图
                let imgSeen = false;
                for (const it of out) {
                    if (it.has_image && !imgSeen) { imgSeen = true; }
                    else { it.img_src = ''; }
                }
                return out;
            }""",
            [list_sel, box_sel, MESSAGE_CONTENT],
        )
        messages: list[dict[str, Any]] = []
        for item in data or []:
            text = _clean_message_text(item.get("text"))
            if item.get("has_image") or text:
                kind = "image" if item.get("has_image") else "text" if item.get("is_user_bubble") else "system"
                messages.append({
                    "from_me": bool(item.get("from_me")),
                    "kind": kind,
                    "text": text,
                    "img_src": str(item.get("img_src") or ""),
                    "ts": "",
                })
        return messages[:limit]

    # ── 图片消息截图 ─────────────────────────
    async def capture_newest_image_png(self, expected_src: str) -> bytes:
        """Export the verified chat image at its loaded native resolution as PNG.

        Element screenshots shrink dense questions to the chat thumbnail size.
        Never silently fall back to a low-resolution thumbnail.
        """
        if not expected_src:
            raise DouyinPageError('图片来源为空，无法核对当前消息')
        try:
            await self.page.wait_for_function('''([listSel, src]) => {
                const list = document.querySelector(listSel);
                return list && [...list.querySelectorAll('img')].some(el =>
                    (el.currentSrc || el.src) === src && el.complete && el.naturalWidth > 0);
            }''', arg=[','.join(MESSAGE_LIST), expected_src], timeout=5000)
            # Locate and export in one DOM snapshot; scrolling can recycle image nodes.
            exported = await self.page.evaluate('''([listSel, src]) => {
                const list = document.querySelector(listSel);
                const matches = list ? [...list.querySelectorAll('img')].filter(el => {
                    const r = el.getBoundingClientRect();
                    return (el.currentSrc || el.src) === src && el.complete && el.naturalWidth > 0 && r.width > 0 && r.height > 0;
                }) : [];
                matches.sort((a,b) => b.getBoundingClientRect().y - a.getBoundingClientRect().y);
                const el = matches[0];
                if (!el) throw new Error('Verified image changed or is not loaded');
                const w = el.naturalWidth, h = el.naturalHeight;
                if (w * h > 25000000) throw new Error('Image exceeds 25 megapixels');
                const canvas = document.createElement('canvas');
                canvas.width = w; canvas.height = h;
                canvas.getContext('2d').drawImage(el, 0, 0);
                return {url: canvas.toDataURL('image/png'), width:w, height:h,
                        displayWidth:el.getBoundingClientRect().width};
            }''', [','.join(MESSAGE_LIST), expected_src])
            logger.info('Image input: native=%sx%s display_width=%.0f',
                        exported['width'], exported['height'], exported['displayWidth'])
            return base64.b64decode(exported['url'].split(',', 1)[1], validate=True)
        except DouyinPageError:
            raise
        except Exception as exc:
            raise DouyinPageError(f'图片消息截图失败: {exc}') from exc

    # ── 发送文字消息 ──────────────────────────────────────────
    async def send_text(self, text: str) -> None:
        editor = await first_visible(self.page, MESSAGE_INPUTS, self.timeout_ms)
        draft = (await editor.inner_text()).replace('\u200b', '').replace('\ufeff', '').strip()
        if draft:
            raise MessageNotSent("输入框已有草稿，保留原文并暂停发送")
        try:
            await editor.click(timeout=5000)
        except Exception:
            pass
        try:
            await editor.focus()
        except Exception:
            pass
        await self.page.wait_for_timeout(300)
        await self.page.keyboard.insert_text(text)
        # 确认文字确实进了输入框
        try:
            await self.page.wait_for_function(
                r"""([txt, inputSel]) => {
                    const sels = inputSel.split('|').filter(Boolean);
                    const es = [...sels.flatMap(sel => document.querySelectorAll(sel)),
                                ...document.querySelectorAll('[contenteditable="true"]')];
                    const norm = value => (value || '').replace(/[\s\u200b\u200c\u200d\ufeff]+/g, '');
                    return es.some(e => norm(e.innerText || e.textContent || e.value) === norm(txt));
                }""",
                arg=[text, "|".join(MESSAGE_INPUTS)],
                timeout=6000,
            )
        except Exception as exc:
            raise MessageNotSent("文字没能写进输入框（页面结构可能变了）") from exc

        await self.page.wait_for_timeout(500)
        await self._trigger_send()
        await self._confirm_sent(text)

    async def _trigger_send(self) -> None:
        for selector in SEND_BUTTONS:
            btn = self.page.locator(selector).first
            try:
                if await btn.count() and await btn.is_visible():
                    await btn.click(timeout=3000)
                    return
            except Exception:
                continue
        await self.page.keyboard.press("Enter")

    async def _confirm_sent(self, expected_text: str) -> None:
        """发送后确认：新气泡确实出现在聊天区（自己发的、最新一条、内容匹配）。

        和 read_messages 用同一套可靠判断：按气泡在页面上的垂直位置找“最新”，
        用气泡相对聊天区中线偏左/偏右判断是不是自己发的（不再依赖 isFromMe class，
        也不依赖 DOM 顺序），避免“其实发出去了却误报失败”。
        """
        needle = expected_text[:60].replace(" ", "")
        list_sel = ",".join(MESSAGE_LIST)
        box_sel = ",".join(MESSAGE_BOXES)
        try:
            await self.page.wait_for_function(
                r"""([needle, listSel, boxSel, contentSel]) => {
                    const norm = v => (v || '').replace(/[\s\u200b\u200c\u200d\ufeff]+/g, '').trim();
                    const list = document.querySelector(listSel);
                    if (!list) return false;
                    const lr = list.getBoundingClientRect();
                    const centerX = lr.x + lr.width / 2;
                    const items = [];
                    list.querySelectorAll(boxSel).forEach(box => {
                        const br = box.getBoundingClientRect();
                        if (br.width === 0 || br.height === 0) return;
                        const content = box.querySelector(contentSel) || box;
                        const cr = content.getBoundingClientRect();
                        let mine = false;
                        if (cr.width > 0 && cr.width < lr.width * 0.8) {
                            mine = (cr.x + cr.width / 2) > centerX;
                        } else {
                            const img = box.querySelector('img');
                            if (img) {
                                const ir = img.getBoundingClientRect();
                                mine = ir.x > centerX;
                            }
                        }
                        items.push({y: br.y, mine, text: norm(content.innerText)});
                    });
                    // 垂直位置越靠下越新：y 升序后取最后几条（最新），再逐条检查
                    items.sort((a, b) => a.y - b.y);
                    const newest = items.slice(-3).reverse();
                    return newest.some(box => box.mine && box.text.length > 0 &&
                        (needle.length === 0 ||
                         box.text.indexOf(norm(needle)) >= 0 ||
                         norm(needle).indexOf(box.text) >= 0));
                }""",
                arg=[needle, list_sel, box_sel, MESSAGE_CONTENT],
                timeout=15000,
            )
        except Exception as exc:
            raise DouyinPageError("发送后没能确认新消息出现，为避免重复发送不再自动重试") from exc
    # ── 故障现场保存 ──────────────────────────────────────────
    async def save_failure_artifacts(self, folder: str | Path, tag: str) -> list[str]:
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        saved = []
        safe = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff_-]+", "-", tag).strip("-") or "unknown"
        stamp = time.strftime("%Y%m%d-%H%M%S")
        try:
            png = folder / f"{stamp}-{safe}.png"
            await self.page.screenshot(path=str(png), full_page=False)
            saved.append(str(png))
        except Exception:
            pass
        try:
            html = folder / f"{stamp}-{safe}.html"
            html.write_text(await self.page.content(), encoding="utf-8")
            saved.append(str(html))
        except Exception:
            pass
        try:
            convo = await self.list_conversations()
            j = folder / f"{stamp}-{safe}-conversations.json"
            j.write_text(json.dumps(convo, ensure_ascii=False, indent=2), encoding="utf-8")
            saved.append(str(j))
        except Exception:
            pass
        return saved
