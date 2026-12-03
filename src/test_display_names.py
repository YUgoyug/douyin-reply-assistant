import unittest
from unittest.mock import Mock
from douyin_chat import DouyinChat, display_name_key
from all_private import candidates

class DisplayNameTests(unittest.IsolatedAsyncioTestCase):
    def test_only_html_space_is_normalized(self):
        self.assertEqual(display_name_key('sample\u00a017'), 'sample 17')
        self.assertNotEqual(display_name_key('sample17'), display_name_key('sample 17'))

    def test_ambiguous_rows_are_excluded(self):
        rows = [{'title': name, 'private_candidate': True} for name in ('sample 17', 'sample\u00a017')]
        self.assertEqual(candidates(rows), [])

    async def test_cached_identity_matches_html_space(self):
        chat = DouyinChat(Mock())
        user = {'nickname': 'sample 17', 'short_id': '123'}
        chat._user_info_events = [user]
        self.assertEqual(await chat._partner_for_header('sample\u00a017'), user)

    async def test_multiple_accounts_with_same_name_fail_closed(self):
        chat = DouyinChat(Mock())
        chat._user_info_events = [{'nickname':'sample 17','short_id':'123'},
                                  {'nickname':'sample\u00a017','short_id':'456'}]
        self.assertIsNone(await chat._partner_for_header('sample\u00a017'))

    async def test_account_mismatch_still_rejected(self):
        chat = DouyinChat(Mock())
        ok, _ = await chat._identity_ok({'nickname':'sample 17','short_id':'123'},
                                      name='sample\u00a017', douyin_id='456')
        self.assertFalse(ok)
