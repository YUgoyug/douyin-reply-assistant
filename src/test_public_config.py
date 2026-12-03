import copy
import unittest
from config_loader import DEFAULTS, validate_config

class PublicConfigTests(unittest.TestCase):
    def test_empty_whitelist_allowed_only_for_all_private_scope(self):
        cfg = copy.deepcopy(DEFAULTS)
        cfg['ai']['api_key'] = 'test-placeholder'
        cfg['reply']['scope'] = 'all_incoming_private'
        validate_config(cfg)
        cfg['reply'].pop('scope')
        with self.assertRaises(ValueError):
            validate_config(cfg)
