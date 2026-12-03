import asyncio
import unittest
from douyin_chat import DouyinChat, _extract_user_payloads


class IdentityTests(unittest.TestCase):
    def test_batch_keeps_selected_user_even_when_another_user_is_last(self):
        selected = {'nickname': 'selected', 'unique_id': 'test-1', 'sec_uid': 's1'}
        other = {'nickname': 'other', 'unique_id': 'test-2', 'sec_uid': 's2'}
        self.assertEqual(_extract_user_payloads({'data': [selected, other]}), [selected, other])

    def test_pinned_id_rejects_different_account(self):
        chat = DouyinChat.__new__(DouyinChat)
        chat.owner_id = ''
        ok, _ = asyncio.run(chat._identity_ok(
            {'nickname': 'same-name', 'unique_id': 'wrong'}, name='same-name', douyin_id='expected'))
        self.assertFalse(ok)


if __name__ == '__main__':
    unittest.main()
