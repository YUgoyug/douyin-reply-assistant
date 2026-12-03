import unittest
from prompts import pending_text_turn
from state_store import msg_fingerprint

def incoming(text):
    return {'text': text, 'kind': 'text', 'from_me': False}

class PendingTurnTests(unittest.TestCase):
    def test_three_messages_are_combined_in_original_order(self):
        old = {'text': 'previous reply', 'kind': 'text', 'from_me': True}
        history, text, count = pending_text_turn([incoming('third'), incoming('second'), incoming('first'), old])
        self.assertEqual(text, 'first\nsecond\nthird')
        self.assertEqual(count, 3)
        self.assertEqual(history, [old])
    def test_does_not_repeat_handled_or_baseline_messages(self):
        messages = [incoming('new'), incoming('handled'), incoming('old')]
        history, text, count = pending_text_turn(messages, msg_fingerprint('handled'))
        self.assertEqual(text, 'new')
        self.assertEqual(history, messages[1:])
    def test_media_boundary_is_not_invented_as_text(self):
        media = {'text': '[picture]', 'kind': 'image', 'from_me': False}
        history, text, count = pending_text_turn([incoming('new'), media, incoming('old')])
        self.assertEqual(text, 'new')
        self.assertEqual(history[0], media)

if __name__ == '__main__':
    unittest.main()
