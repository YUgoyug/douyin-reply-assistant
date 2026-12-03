import unittest

from all_private import defer_failure, incoming_candidates, retry_ready, defer_rate_limit


class RetryQueueTests(unittest.TestCase):
    def test_transient_image_failure_retries_quickly_with_bounded_backoff(self):
        registry = {}
        self.assertEqual([defer_failure(registry, 'image', now=100, base_delay=3) for _ in range(9)],
                         [3, 6, 12, 24, 48, 96, 192, 300, 300])
    def test_rate_limit_keeps_pending_without_blocking_other_contacts(self):
        registry = {'pending_contacts': ['healthy']}
        self.assertTrue(defer_rate_limit(registry, 'limited', '达到每小时回复上限，本轮跳过', now=100))
        rows = [{'title':'limited'},{'title':'healthy'}]
        self.assertIn('limited',registry['pending_contacts'])
        self.assertEqual(retry_ready(rows,registry,now=101),[rows[1]])
        self.assertEqual(retry_ready(rows,registry,now=160),rows)

    def test_own_latest_message_does_not_schedule_another_reply(self):
        registry = {}
        self.assertFalse(defer_rate_limit(registry,'friend','最新一条是自己发的，等对方回复',now=100))
        self.assertEqual(registry,{})

    def test_failed_contact_does_not_delay_other_pending_contacts(self):
        registry = {'pending_contacts': ['failed', 'healthy']}
        rows = [{'title': 'failed'}, {'title': 'healthy'}]
        self.assertEqual(defer_failure(registry, 'failed', now=100), 60)
        pending = incoming_candidates(rows, registry)
        self.assertEqual(retry_ready(pending, registry, now=101), [rows[1]])
        self.assertIn('failed', registry['pending_contacts'])
        self.assertEqual(retry_ready(pending, registry, now=160), rows)

    def test_repeated_unread_does_not_cancel_cooldown(self):
        registry = {}
        row = {'title': 'failed', 'preview': 'hello', 'has_unread': True}
        defer_failure(registry, 'failed', now=100)
        self.assertEqual(retry_ready(incoming_candidates([row], registry), registry, now=110), [])

    def test_backoff_is_bounded(self):
        registry = {}
        self.assertEqual([defer_failure(registry, 'failed', now=100) for _ in range(6)],
                         [60, 120, 240, 300, 300, 300])
