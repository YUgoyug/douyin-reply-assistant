# -*- coding: utf-8 -*-
"""浏览器与登录态管理。

两种登录方式（二选一，推荐方式一）：
1. 电脑浏览器导出 Cookie JSON（Cookie-Editor 插件，JSON 数组格式）-> 放到 state/cookies.json
2. 用 --login-qr 在带界面的电脑上扫码登录一次，自动保存登录态到 state/douyin_storage.json

主程序启动时优先用 storage_state；没有则读 cookies_file。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Any

from playwright.async_api import BrowserContext, Page, Playwright, async_playwright

logger = logging.getLogger("douyin.browser")


class LoginError(RuntimeError):
    pass


# ── Cookie 转换 ──────────────────────────────────────────────


def _convert_cookie_json(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, dict) or not entry.get("name") or "value" not in entry:
            continue
        cookie: dict[str, Any] = {
            "name": entry["name"],
            "value": entry["value"],
            "domain": entry.get("domain") or ".douyin.com",
            "path": entry.get("path") or "/",
        }
        if entry.get("expirationDate") is not None and entry.get("session") is False:
            cookie["expires"] = int(entry["expirationDate"])
        elif entry.get("expires") is not None:
            cookie["expires"] = int(entry["expires"])
        else:
            cookie["expires"] = -1
        cookie["httpOnly"] = bool(entry.get("httpOnly", False))
        cookie["secure"] = bool(entry.get("secure", False))
        same_site = str(entry.get("sameSite") or "").lower()
        if same_site in ("no_restriction", "none"):
            cookie["sameSite"] = "None"
        elif same_site == "strict":
            cookie["sameSite"] = "Strict"
        elif same_site == "lax":
            cookie["sameSite"] = "Lax"
        out.append(cookie)
    return out


def load_cookie_entries(path: str | Path) -> list[dict[str, Any]]:
    p = Path(path)
    if not p.exists():
        raise LoginError(f"找不到 Cookie 文件: {p}")
    raw = p.read_text(encoding="utf-8")
    data = json.loads(raw)
    if isinstance(data, dict) and isinstance(data.get("cookies"), list):
        data = data["cookies"]
    if not isinstance(data, list) or not data:
        raise LoginError(f"Cookie 文件格式不对：{p} 需要是 Cookie-Editor 导出的 JSON 数组")
    return _convert_cookie_json(data)


def storage_state_path(cfg: dict[str, Any]) -> Path:
    return Path(cfg["account"]["storage_state"])


def cookies_file_path(cfg: dict[str, Any]) -> Path:
    return Path(cfg["account"]["cookies_file"])


def has_any_login_material(cfg: dict[str, Any]) -> bool:
    return storage_state_path(cfg).exists() or cookies_file_path(cfg).exists()


# ── 浏览器会话 ───────────────────────────────────────────────


class BrowserSession:
    """管理 playwright/chromium/context/page 的生命周期。"""

    def __init__(self, cfg: dict[str, Any], *, headless: bool | None = None) -> None:
        self.cfg = cfg
        self.headless = bool(cfg["account"].get("headless", True)) if headless is None else headless
        self._pw: Playwright | None = None
        self.browser = None
        self.context: BrowserContext | None = None
        self.page: Page | None = None

    async def start(self, *, login_source: str = "auto") -> None:
        self._pw = await async_playwright().start()
        self.browser = await self._pw.chromium.launch(headless=self.headless)
        locale = self.cfg["account"].get("locale", "zh-CN")
        ss = storage_state_path(self.cfg)
        cf = cookies_file_path(self.cfg)
        try:
            if login_source == "none":
                self.context = await self.browser.new_context(locale=locale)
            elif login_source == "storage":
                if not ss.exists():
                    raise LoginError(f"没有找到登录态文件: {ss}")
                self.context = await self.browser.new_context(storage_state=str(ss), locale=locale)
            elif login_source == "cookies":
                if not cf.exists():
                    raise LoginError(f"没有找到 Cookie 文件: {cf}")
                self.context = await self.browser.new_context(locale=locale)
                await self.context.add_cookies(load_cookie_entries(cf))
            else:  # auto：优先 storage，其次 cookies
                if ss.exists():
                    self.context = await self.browser.new_context(storage_state=str(ss), locale=locale)
                elif cf.exists():
                    self.context = await self.browser.new_context(locale=locale)
                    await self.context.add_cookies(load_cookie_entries(cf))
                else:
                    raise LoginError(
                        "还没有登录凭证：请先把抖音 Cookie 导出成 JSON 放到 state/cookies.json，"
                        "或在带界面的电脑上运行 --login-qr 扫码登录一次"
                    )
        except Exception:
            await self.stop()
            raise
        self.page = await self.context.new_page()

    async def stop(self) -> None:
        for closer in (self._close_page, self._close_context, self._close_browser, self._close_pw):
            try:
                await closer()
            except Exception:
                pass

    async def _close_page(self) -> None:
        if self.page is not None:
            try:
                await self.page.close()
            finally:
                self.page = None

    async def _close_context(self) -> None:
        if self.context is not None:
            try:
                await self.context.close()
            finally:
                self.context = None

    async def _close_browser(self) -> None:
        if self.browser is not None:
            try:
                await self.browser.close()
            finally:
                self.browser = None

    async def _close_pw(self) -> None:
        if self._pw is not None:
            try:
                await self._pw.stop()
            finally:
                self._pw = None

    async def save_storage(self) -> Path:
        if self.context is None:
            raise LoginError("浏览器还没启动")
        target = storage_state_path(self.cfg)
        target.parent.mkdir(parents=True, exist_ok=True)
        await self.context.storage_state(path=str(target))
        return target


# ── 扫码登录 ─────────────────────────────────────────────────


async def login_by_qr(cfg: dict[str, Any], timeout_seconds: int = 300) -> Path:
    """打开有界面的浏览器到抖音聊天页，等用户用手机扫码登录后保存登录态。

    服务器没有图形界面时不要用这个命令；请在带桌面的电脑上登录一次后把
    state/douyin_storage.json（或 cookies.json）传到服务器。
    """
    from douyin_chat import DouyinChat  # 局部导入，避免与其它模块的顶层导入相互依赖

    session = BrowserSession(cfg, headless=False)
    await session.start(login_source="none")  # 不带任何凭证，先扫码
    try:
        page = session.page
        assert page is not None
        await page.goto(cfg["account"]["chat_url"], wait_until="domcontentloaded")
        print("请在自动打开的浏览器里，用手机抖音 App 扫码登录。")
        print(f"等待扫码，最长 {timeout_seconds} 秒……（登录后能看到私信页面即自动保存）")
        deadline = time.time() + timeout_seconds
        while time.time() < deadline:
            await page.wait_for_timeout(2500)
            url = page.url
            chat = DouyinChat(page)
            state = await chat.login_state()
            if state == "ok":
                await page.wait_for_timeout(4000)
                saved = await session.save_storage()
                print(f"登录成功，登录态已保存到: {saved}")
                return saved
            if state == "risk":
                print("页面出现安全验证，请在浏览器里手动完成验证后继续等待……")
            if "/chat" not in url and "/messages" not in url:
                await page.goto(cfg["account"]["chat_url"], wait_until="domcontentloaded")
        raise LoginError(f"等待扫码超时（{timeout_seconds} 秒），请重试")
    finally:
        await session.stop()
