import base64
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import AsyncMock, Mock
from audit_logger import AuditLogger
from config_loader import DEFAULTS
from douyin_chat import DouyinPageError
from prompts import pending_image_turn
from reply_engine import decide_reply
from runner import handle_friend
from state_store import StateStore, msg_fingerprint
from all_private import incoming_candidates

IMAGE = {'kind':'image','from_me':False,'text':'','img_src':'image-one'}
QUESTION = {'kind':'text','from_me':False,'text':'这是什么？','img_src':''}

class ImageReplies(unittest.IsolatedAsyncioTestCase):
    def test_successive_images_trigger_even_when_open_and_read(self):
        registry = {}
        row = {'title':'friend','preview':'[image]','active_image_key':'first'}
        self.assertEqual(incoming_candidates([row], registry), [])
        self.assertEqual(incoming_candidates([row], registry), [])
        self.assertEqual(incoming_candidates([{**row,'active_image_key':'second'}],registry)[0]['title'],'friend')

    def test_question_after_image_includes_both(self):
        result = pending_image_turn([QUESTION, IMAGE])
        self.assertEqual(result[1:], ('[图片]\n这是什么？', 2, 'image-one'))

    def test_does_not_attach_already_answered_image(self):
        self.assertIsNone(pending_image_turn([QUESTION, IMAGE], msg_fingerprint('__image__|image-one')))
        self.assertIsNone(pending_image_turn([QUESTION, {**QUESTION,'from_me':True}, IMAGE]))

    def test_disabled_and_own_images_do_not_reply(self):
        for msg, cfg in [(IMAGE, {'images':{'enabled':False}}), ({**IMAGE,'from_me':True}, {'images':{'enabled':True}})]:
            self.assertEqual(decide_reply(friend='f',messages=[msg],friend_state={},reply_cfg=cfg).action,'nothing')

    async def run_case(self, *, changed=False, capture_error=False):
        with tempfile.TemporaryDirectory() as folder:
            cfg = deepcopy(DEFAULTS)
            cfg['reply']['typing_delay_seconds'] = {'min': 0, 'max': 0}
            cfg['reply']['extra_wait_before_reply_seconds'] = {'min': 0, 'max': 0}
            cfg['reply']['enabled'] = True
            cfg['reply']['images']['enabled'] = True
            chat = Mock()
            chat.open_friend = AsyncMock(return_value={'nickname':'friend','unique_id':'friend-id'})
            chat.read_messages = AsyncMock(side_effect=[[IMAGE], [{**IMAGE,'img_src':'changed' if changed else 'image-one'}]])
            chat.capture_newest_image_png = AsyncMock(return_value=b'png')
            if capture_error:
                chat.capture_newest_image_png.side_effect = DouyinPageError('missing image')
            chat._right_header_name = AsyncMock(return_value='friend')
            chat.send_text = AsyncMock()
            ai = Mock()
            ai.chat.return_value = '看到了'
            result = await handle_friend(chat=chat,cfg=cfg,friend={'name':'friend','douyin_id':'friend-id'},
                store=StateStore(Path(folder)/'state.json'),audit=AuditLogger(Path(folder)/'audit.jsonl'),ai=ai,dry_run=False)
            return result,chat,ai

    async def test_image_passed_to_model_and_reply_sent(self):
        result,chat,ai = await self.run_case()
        self.assertEqual(result['action'],'replied')
        self.assertEqual(ai.chat.call_args.kwargs['image_b64'],base64.b64encode(b'png').decode())
        chat.capture_newest_image_png.assert_awaited_once_with('image-one')
        chat.send_text.assert_awaited_once()

    async def test_changed_image_prevents_stale_reply(self):
        result,chat,_ = await self.run_case(changed=True)
        self.assertEqual(result['action'],'nothing')
        chat.send_text.assert_not_awaited()

    async def test_failed_capture_never_generates_or_sends(self):
        result,chat,ai = await self.run_case(capture_error=True)
        self.assertEqual(result['action'],'error')
        self.assertEqual(result['retry_base_seconds'],3)
        ai.chat.assert_not_called()
        chat.send_text.assert_not_awaited()
