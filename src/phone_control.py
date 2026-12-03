"""Authenticated, loopback-only phone control; expose only through HTTPS tunnel."""
import hashlib
import hmac
import json
import os
import secrets
import socket
import subprocess
import threading
import time
from collections import deque
from datetime import datetime
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
PORT = 18990
MARKER = '\n\n【手机控制页的回复偏好】\n'
LOCK = threading.Lock()

def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return {} if default is None else default

def atomic_json(path, data):
    path = Path(path)
    tmp = path.with_name(path.name + '.phone.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(tmp, path)

def load_password(root=ROOT):
    path = root / 'state/phone-control-password.txt'
    if not path.exists():
        path.write_text(secrets.token_urlsafe(18), encoding='utf-8')
    return path.read_text(encoding='utf-8').strip()

def process_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == 'nt':
        import ctypes
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        code = ctypes.c_ulong()
        ok = ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(handle)
        return bool(ok and code.value == 259)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False

def gateway_online():
    try:
        with socket.create_connection(('127.0.0.1', 18789), timeout=0.5):
            return True
    except OSError:
        return False

def public_state(root=ROOT):
    cfg = read_json(root / 'config/config.json')
    state = read_json(root / 'state/all-private-status.json')
    registry = read_json(root / 'state/all-private-registry.json')
    enabled = bool(cfg.get('reply', {}).get('enabled')) and not (root / 'state/stop-auto-replies').exists()
    alive = process_alive(state.get('pid'))
    mode = ('running' if alive and state.get('mode') == 'running' else 'starting_or_offline') if enabled else 'stopped'
    error_message = ''
    if enabled and state.get('mode') == 'error' and not alive:
        mode = 'error'
        error_message = '电脑磁盘空间不足，程序已退出' if 'No space left' in state.get('error','') else '程序因错误退出，请检查电脑上的运行日志'
    events = []
    try:
        with (root / 'logs/reply_audit.jsonl').open(encoding='utf-8') as f:
            for line in deque(f, maxlen=20):
                try:
                    e = json.loads(line)
                    events.append({k:e.get(k) for k in ('ts','event','friend','elapsed_ms','used_image')})
                except ValueError:
                    continue
    except OSError:
        pass
    return {'mode':mode,'enabled':enabled,'error_message':error_message,'gateway_online':gateway_online(),
            'updated_at':state.get('updated_at'),'cycle':state.get('cycle'),
            'pending_count':len(registry.get('pending_contacts', [])),
            'retry_count':len(registry.get('retry_failures', {})),
            'images':bool(cfg.get('reply', {}).get('images', {}).get('enabled')),
            'hour_limit':cfg.get('reply', {}).get('max_per_friend_per_hour'),
            'day_limit':cfg.get('reply', {}).get('max_per_friend_per_day'),
            'preference':cfg.get('phone_control', {}).get('preference',''),
            'events':list(reversed(events))}

def update_settings(data, root=ROOT):
    if set(data) - {'images', 'preference'}:
        raise ValueError('包含不支持的设置')
    if 'images' in data and type(data['images']) is not bool:
        raise ValueError('图片开关必须为开或关')
    if 'preference' in data and (not isinstance(data['preference'],str) or len(data['preference']) > 1000):
        raise ValueError('回复偏好最多1000字')
    cfg = read_json(root / 'config/config.json')
    if not cfg.get('ai') or not cfg.get('prompts'):
        raise ValueError('配置文件不可用，未保存')
    if 'images' in data:
        cfg['reply']['images']['enabled'] = data['images']
    if 'preference' in data:
        preference = data['preference'].strip()
        base = cfg['prompts']['system_prompt'].split(MARKER, 1)[0]
        suffix = preference.replace('{','{{').replace('}','}}')
        cfg['prompts']['system_prompt'] = base + (MARKER + suffix if preference else '')
        cfg.setdefault('phone_control', {})['preference'] = preference
    atomic_json(root / 'config/config.json', cfg)

def bot_action(action, root=ROOT):
    if action not in ('start','stop'):
        raise ValueError('不支持的操作')
    if action == 'start' and not gateway_online():
        raise ValueError('ChatGPT连接服务未启动，请先在电脑上恢复连接')
    # Graceful-stop completion must precede a new start.
    if action == 'start':
        state = read_json(root / 'state/all-private-status.json')
        if (root / 'state/stop-auto-replies').exists():
            for _ in range(20):
                if not process_alive(state.get('pid')):
                    break
                time.sleep(0.5)
            else:
                raise ValueError('上一轮正在停止，请稍后再点开启')
    result = subprocess.run(['powershell.exe','-NoProfile','-ExecutionPolicy','Bypass','-File',str(root / f'{action}-auto.ps1')],
                            cwd=root,capture_output=True,timeout=25,
                            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if result.returncode:
        raise ValueError('操作未完成，请在电脑上检查运行日志')

class ControlServer(ThreadingHTTPServer):
    daemon_threads = True
    def __init__(self, address, root=ROOT):
        self.root = Path(root)
        self.password = load_password(self.root)
        self.sessions = {}
        self.failures = {}
        self.auth_lock = threading.Lock()
        super().__init__(address, Handler)

class Handler(BaseHTTPRequestHandler):
    server_version = 'PhoneControl'
    def log_message(self, *_):
        pass

    def host_allowed(self):
        host = self.headers.get('Host','').lower()
        allowed = {f'127.0.0.1:{self.server.server_port}', f'localhost:{self.server.server_port}'}
        url = read_json(self.server.root / 'state/phone-public.json').get('url','')
        if url:
            allowed.add(urlsplit(url).netloc.lower())
        return host in allowed

    def origin_allowed(self):
        host = self.headers.get('Host','').lower()
        expected = ('http://' if host.startswith(('127.0.0.1:','localhost:')) else 'https://') + host
        return self.headers.get('Origin') == expected

    def reply(self, status, data, *, mime='application/json; charset=utf-8', cookie=None):
        payload = data if isinstance(data,bytes) else json.dumps(data,ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header('Content-Type',mime)
        self.send_header('Content-Length',str(len(payload)))
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('X-Frame-Options','DENY')
        self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        if cookie:
            self.send_header('Set-Cookie',cookie)
        self.end_headers()
        self.wfile.write(payload)

    def authenticated(self):
        try:
            cookies=SimpleCookie(self.headers.get('Cookie',''))
            token=cookies['phone_session'].value
        except (KeyError,ValueError):
            return False
        key=hashlib.sha256(token.encode()).hexdigest()
        return self.server.sessions.get(key,0) > time.time()

    def do_GET(self):
        if not self.host_allowed():
            return self.reply(403,{'error':'访问地址不匹配'})
        path=urlsplit(self.path).path
        assets={'/':('index.html','text/html; charset=utf-8'),'/app.js':('app.js','text/javascript; charset=utf-8'),'/style.css':('style.css','text/css; charset=utf-8')}
        if path in assets:
            name,mime=assets[path]
            return self.reply(200,(self.server.root/'phone-ui'/name).read_bytes(),mime=mime)
        if not self.authenticated():
            return self.reply(401,{'error':'请先登录'})
        if path=='/api/status':
            return self.reply(200,public_state(self.server.root))
        return self.reply(404,{'error':'页面不存在'})

    def do_POST(self):
        if not self.host_allowed() or not self.origin_allowed():
            return self.reply(403,{'error':'请求来源不匹配'})
        if self.headers.get('Content-Type','').split(';')[0] != 'application/json':
            return self.reply(415,{'error':'需要JSON请求'})
        try:
            length=int(self.headers.get('Content-Length','0'))
            if not 0 < length <= 20000:
                return self.reply(413,{'error':'请求过大或为空'})
            data=json.loads(self.rfile.read(length))
            if not isinstance(data,dict):
                raise ValueError()
        except (ValueError,UnicodeDecodeError):
            return self.reply(400,{'error':'请求格式不正确'})
        path=urlsplit(self.path).path
        if path=='/api/login':
            peer=self.headers.get('CF-Connecting-IP',self.client_address[0])[:100]
            now=time.time()
            with self.server.auth_lock:
                attempts=[t for t in self.server.failures.get(peer,[]) if now-t<60]
                if len(attempts)>=5:
                    return self.reply(429,{'error':'尝试过于频繁，请一分钟后再试'})
                if not isinstance(data.get('password'),str) or not hmac.compare_digest(data['password'].encode(),self.server.password.encode()):
                    self.server.failures[peer]=attempts+[now]
                    return self.reply(401,{'error':'访问密码不正确'})
                self.server.failures.pop(peer,None)
                self.server.sessions={k:v for k,v in self.server.sessions.items() if v>now}
                token=secrets.token_urlsafe(32)
                self.server.sessions[hashlib.sha256(token.encode()).hexdigest()]=now+43200
            return self.reply(200,{'ok':True},cookie=f'phone_session={token}; Path=/; HttpOnly; Secure; SameSite=Strict; Max-Age=43200')
        if not self.authenticated():
            return self.reply(401,{'error':'请先登录'})
        try:
            with LOCK:
                if path=='/api/start':
                    bot_action('start',self.server.root)
                elif path=='/api/stop':
                    bot_action('stop',self.server.root)
                elif path=='/api/settings':
                    update_settings(data,self.server.root)
                elif path=='/api/logout':
                    cookie=SimpleCookie(self.headers.get('Cookie',''))
                    key=hashlib.sha256(cookie['phone_session'].value.encode()).hexdigest()
                    self.server.sessions.pop(key,None)
                    return self.reply(200,{'ok':True},cookie='phone_session=; Path=/; HttpOnly; Secure; SameSite=Strict; Max-Age=0')
                else:
                    return self.reply(404,{'error':'操作不存在'})
            self.reply(200,{'ok':True})
        except ValueError as error:
            self.reply(400,{'error':str(error)})
        except Exception:
            self.reply(500,{'error':'操作失败，设置可能未保存，请刷新确认'})

if __name__=='__main__':
    os.chdir(ROOT)
    server=ControlServer(('127.0.0.1',PORT))
    atomic_json(ROOT/'state/phone-control.pid.json',{'pid':os.getpid(),'port':PORT})
    print(f'Phone control listening on loopback port {PORT}',flush=True)
    server.serve_forever()
