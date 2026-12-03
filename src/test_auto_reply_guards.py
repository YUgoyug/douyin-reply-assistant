import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import AsyncMock, patch
from all_private import candidates
from audit_logger import AuditLogger
from config_loader import DEFAULTS
from douyin_chat import DouyinPageError, MessageNotSent
from runner import handle_friend
from state_store import StateStore

MESSAGE = {'text': 'hello', 'from_me': False, 'kind': 'text', 'img_src': ''}

class FakeAI:
    def chat(self, *args, **kwargs):
        return 'hello back'

class FakeChat:
    def __init__(self, changed=False, fail=False):
        self.reads = 0
        self.sent = []
        self.changed = changed
        self.fail = fail
    async def open_friend(self, *args, **kwargs):
        return {'nickname': 'friend', 'unique_id': 'friend-id'}
    async def read_messages(self, **kwargs):
        self.reads += 1
        return [{**MESSAGE, 'from_me': self.changed and self.reads > 1}]
    async def _right_header_name(self):
        return 'friend'
    async def send_text(self, text):
        self.sent.append(text)
        if self.fail:
            raise DouyinPageError('uncertain')

class Guards(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.cfg = deepcopy(DEFAULTS)
        self.cfg['reply']['enabled'] = True
        self.cfg['reply']['typing_delay_seconds'] = {'min': 0, 'max': 0}
        self.cfg['reply']['extra_wait_before_reply_seconds'] = {'min': 0, 'max': 0}
        self.store = StateStore(Path(self.temp.name)/'state.json')
        self.audit = AuditLogger(Path(self.temp.name)/'audit.jsonl')
    async def asyncTearDown(self):
        self.temp.cleanup()
    async def call(self, chat):
        return await handle_friend(chat=chat, cfg=self.cfg,
            friend={'name': 'friend', 'douyin_id': 'friend-id'}, store=self.store,
            audit=self.audit, ai=FakeAI(), dry_run=False)
    def test_groups_unknown_and_duplicate_names_excluded(self):
        rows = [{'title': 'private', 'private_candidate': True},
            {'title': 'group', 'private_candidate': True, 'group_or_system': True},
            {'title': 'unknown'}, {'title': 'duplicate', 'private_candidate': True},
            {'title': 'duplicate', 'private_candidate': True}]
        self.assertEqual([row['title'] for row in candidates(rows)], ['private'])
    async def test_manual_reply_during_generation_prevents_send(self):
        chat = FakeChat(changed=True)
        self.assertEqual((await self.call(chat))['action'], 'nothing')
        self.assertEqual(chat.sent, [])
    async def test_uncertain_send_is_not_retried(self):
        chat = FakeChat(fail=True)
        self.assertEqual((await self.call(chat))['action'], 'error')
        self.assertEqual((await self.call(chat))['action'], 'error')
        self.assertEqual(len(chat.sent), 1)
    async def test_successful_send_is_not_repeated(self):
        chat = FakeChat()
        self.assertEqual((await self.call(chat))['action'], 'replied')
        self.assertEqual((await self.call(chat))['action'], 'nothing')
        self.assertEqual(len(chat.sent), 1)
    async def test_pre_send_failure_does_not_leave_uncertain_lock(self):
        chat = FakeChat()
        chat.send_text = AsyncMock(side_effect=MessageNotSent('input failed before sending'))
        self.assertEqual((await self.call(chat))['action'], 'error')
        self.assertFalse(self.store.friend_state('friend-id').get('pending_send_fp'))
        self.assertEqual((await self.call(chat))['action'], 'nothing')
        self.assertEqual(chat.send_text.await_count, 1)

if __name__ == '__main__':
    unittest.main()
