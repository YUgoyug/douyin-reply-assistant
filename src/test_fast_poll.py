import unittest
from unittest.mock import AsyncMock, Mock

from douyin_chat import DouyinChat, first_visible
from selectors import LOGIN_MARKERS, LOGIN_REQUIRED_MARKERS, RISK_MARKERS


def fake_page(visible):
    page = Mock()
    locators = {}

    def locator(selector):
        if selector not in locators:
            item = Mock()
            item.first = item
            item.count = AsyncMock(return_value=int(selector in visible))
            item.is_visible = AsyncMock(return_value=selector in visible)
            item.wait_for = AsyncMock(side_effect=AssertionError('unexpected timed wait'))
            locators[selector] = item
        return locators[selector]

    page.locator.side_effect = locator
    page.wait_for_timeout = AsyncMock(side_effect=AssertionError('unexpected sleep'))
    return page


class FastPollTests(unittest.IsolatedAsyncioTestCase):
    async def test_risk_takes_priority_over_logged_in_page(self):
        page = fake_page({RISK_MARKERS[0], LOGIN_MARKERS[0]})
        self.assertEqual(await DouyinChat(page).login_state(fast=True), 'risk')

    async def test_logged_out_takes_priority_over_stale_conversations(self):
        page = fake_page({LOGIN_REQUIRED_MARKERS[0], LOGIN_MARKERS[0]})
        self.assertEqual(await DouyinChat(page).login_state(fast=True), 'login_required')

    async def test_logged_in_without_artificial_wait(self):
        page = fake_page({LOGIN_MARKERS[-1]})
        self.assertEqual(await DouyinChat(page).login_state(fast=True), 'ok')
        page.wait_for_timeout.assert_not_awaited()

    async def test_unknown_is_not_treated_as_logged_in(self):
        self.assertEqual(await DouyinChat(fake_page(set())).login_state(fast=True), 'unknown')

    async def test_visible_fallback_does_not_wait_for_absent_selector(self):
        page = fake_page({'second'})
        self.assertIs(await first_visible(page, ('first', 'second')), page.locator('second'))
        page.locator('first').wait_for.assert_not_awaited()
