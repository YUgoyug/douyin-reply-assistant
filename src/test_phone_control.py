import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
import httpx
from phone_control import ControlServer, MARKER, update_settings

class PhoneControlTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        for folder in ('state','config','logs','phone-ui'):
            (self.root/folder).mkdir()
        self.cfg={'ai':{'api_key':'must-not-leak'},'reply':{'enabled':True,'scope':'all_incoming_private','images':{'enabled':True}},
                  'prompts':{'system_prompt':'BASE {friend} identity rule'}}
        (self.root/'config/config.json').write_text(json.dumps(self.cfg))
        (self.root/'phone-ui/index.html').write_text('<h1>Login</h1>')
        self.server=ControlServer(('127.0.0.1',0),self.root)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.url=f'http://127.0.0.1:{self.server.server_port}'
        self.client=httpx.Client(base_url=self.url,headers={'Origin':self.url},trust_env=False)

    def tearDown(self):
        self.client.close();self.server.shutdown();self.server.server_close();self.temp.cleanup()

    def login(self):
        r=self.client.post('/api/login',json={'password':self.server.password})
        self.assertEqual(r.status_code,200)
        self.assertIn('HttpOnly',r.headers['set-cookie']);self.assertIn('Secure',r.headers['set-cookie'])
        self.client.headers['Cookie']=r.headers['set-cookie'].split(';')[0]

    def test_unauthenticated_reads_and_mutations_are_denied(self):
        self.assertEqual(self.client.get('/api/status').status_code,401)
        for endpoint in ('start','stop','settings'):
            self.assertEqual(self.client.post('/api/'+endpoint,json={}).status_code,401)

    def test_host_and_cross_origin_requests_are_denied(self):
        self.assertEqual(self.client.get('/',headers={'Host':'evil.invalid'}).status_code,403)
        self.login()
        self.assertEqual(self.client.post('/api/stop',json={},headers={'Origin':'https://evil.invalid'}).status_code,403)

    def test_status_never_exposes_api_key_or_password(self):
        self.login()
        r=self.client.get('/api/status')
        self.assertEqual(r.status_code,200)
        self.assertNotIn('must-not-leak',r.text)
        self.assertNotIn(self.server.password,r.text)

    def test_enabled_switch_does_not_hide_disk_full_exit(self):
        (self.root/'state/all-private-status.json').write_text(json.dumps({'mode':'error','error':'[Errno 28] No space left on device'}))
        self.login()
        r=self.client.get('/api/status')
        self.assertEqual(r.json()['mode'],'error')
        self.assertIn('磁盘空间不足',r.json()['error_message'])

    def test_settings_preserve_other_configuration_and_escape_braces(self):
        self.login()
        self.assertEqual(self.client.post('/api/settings',json={'preference':'说 {hello}','images':False}).status_code,200)
        cfg=json.loads((self.root/'config/config.json').read_text(encoding='utf-8'))
        self.assertEqual(cfg['ai'],self.cfg['ai'])
        self.assertEqual(cfg['reply']['scope'],'all_incoming_private')
        self.assertEqual(cfg['prompts']['system_prompt'].format(friend='name'),'BASE name identity rule'+MARKER+'说 {hello}')
        self.assertFalse(cfg['reply']['images']['enabled'])

    def test_arbitrary_commands_and_config_keys_are_rejected(self):
        self.login()
        self.assertEqual(self.client.post('/api/settings',json={'ai':{'api_key':'bad'}}).status_code,400)
        self.assertEqual(self.client.post('/api/exec',json={'cmd':'whoami'}).status_code,404)

    def test_start_and_stop_only_call_allowlisted_actions(self):
        self.login()
        with patch('phone_control.bot_action') as action:
            self.assertEqual(self.client.post('/api/stop',json={}).status_code,200)
            action.assert_called_once_with('stop',self.root)

    def test_login_rate_limit_and_logout(self):
        for _ in range(5):
            self.assertEqual(self.client.post('/api/login',json={'password':'wrong'}).status_code,401)
        self.assertEqual(self.client.post('/api/login',json={'password':'wrong'}).status_code,429)
        self.server.failures.clear()
        self.login()
        self.assertEqual(self.client.post('/api/logout',json={}).status_code,200)
        self.assertEqual(self.client.get('/api/status').status_code,401)

if __name__=='__main__': unittest.main()
