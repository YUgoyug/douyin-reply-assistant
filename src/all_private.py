"""Poll verified one-to-one conversations. Group and unknown rows fail closed."""
import argparse
import asyncio
from collections import Counter
import json
import logging
import msvcrt
import os
from pathlib import Path
import sys
import time
from datetime import datetime

from ai_client import AIClient
from audit_logger import AuditLogger
from browser_manager import BrowserSession
from config_loader import load_config
from douyin_chat import DouyinChat, DouyinPageError, MessageNotSent, display_name_key
from reply_engine import decide_reply
from runner import check_login, handle_friend
from runtime_log import setup_runtime_logging
from state_store import StateStore, text_fingerprint

STOP = Path('state/stop-auto-replies')
REGISTRY = Path('state/all-private-registry.json')
STATUS = Path('state/all-private-status.json')
logger = logging.getLogger('douyin.all-private')

def candidates(rows):
    counts = Counter(display_name_key(row['title']) for row in rows)
    return [row for row in rows if row.get('private_candidate') and not row.get('group_or_system')
            and row.get('title') and counts[display_name_key(row['title'])] == 1]

def approved_candidates(rows, cfg, registry):
    allowed = {f['name']: f['douyin_id'] for f in cfg['whitelist']['friends']
        if f.get('enabled', True) and f.get('name') and f.get('douyin_id')}
    return [row for row in candidates(rows) if row['title'] in allowed
        and registry['contacts'].get(row['title'], {}).get('douyin_id') == allowed[row['title']]]

def write_json(path, data):
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    temp.replace(path)

def scoped_candidates(rows, cfg, registry):
    if cfg['reply'].get('scope') == 'all_incoming_private':
        return candidates(rows)
    return approved_candidates(rows, cfg, registry)

def incoming_candidates(rows, registry):
    """Inspect unread or changed previews; do not act on unchanged historical rows."""
    previews = registry.setdefault('previews', {})
    pending = set(registry.setdefault('pending_contacts', []))
    active_images = registry.setdefault('active_image_previews', {})
    for row in rows:
        name = row['title']
        digest = text_fingerprint(row.get('preview', ''))
        previous = previews.get(name)
        if row.get('has_unread') or (previous is not None and previous != digest):
            pending.add(name)
        # An open conversation may auto-clear unread while its preview remains
        # '[image]' for successive pictures. Track the actual newest image too.
        if 'active_image_key' in row:
            image_key = row['active_image_key']
            if name in active_images and active_images[name] != image_key and image_key:
                pending.add(name)
            active_images[name] = image_key
        previews[name] = digest
    registry['pending_contacts'] = sorted(pending)
    return [row for row in rows if row['title'] in pending]

def retry_ready(rows, registry, now=None):
    now = time.time() if now is None else now
    failures = registry.get('retry_failures', {})
    return [row for row in rows
            if failures.get(row['title'], {}).get('not_before', 0) <= now]

def defer_failure(registry, name, now=None, base_delay=60):
    now = time.time() if now is None else now
    failures = registry.setdefault('retry_failures', {})
    attempts = min(failures.get(name, {}).get('attempts', 0) + 1, 8)
    delay = min(base_delay * 2 ** (attempts - 1), 300)
    failures[name] = {'attempts': attempts, 'not_before': now + delay}
    return delay

def defer_rate_limit(registry, name, reason, now=None):
    if reason not in ('达到每小时回复上限，本轮跳过', '达到每天回复上限，本轮跳过'):
        return False
    now = time.time() if now is None else now
    registry.setdefault('retry_failures', {})[name] = {'attempts': 0, 'not_before': now + 60}
    pending = registry.setdefault('pending_contacts', [])
    if name not in pending:
        pending.append(name)
    return True

class PrivateChat(DouyinChat):
    async def send_text(self, text):
        cfg = load_config('config/config.json')
        if STOP.exists() or not cfg['reply']['enabled']:
            raise MessageNotSent('自动回复已停止，未发送')
        header = await self._right_header_name()
        registry = json.loads(REGISTRY.read_text(encoding='utf-8'))
        rows = scoped_candidates(await self.list_conversations(), cfg, registry)
        if sum(row['title'] == header for row in rows) != 1:
            raise MessageNotSent('会话不符合当前回复范围，未发送')
        await super().send_text(text)

async def run(baseline):
    cfg = load_config('config/config.json')
    if not baseline and (not cfg['reply']['enabled'] or not REGISTRY.exists()):
        raise RuntimeError('Enable replies and complete a baseline before starting.')
    registry = json.loads(REGISTRY.read_text(encoding='utf-8')) if REGISTRY.exists() else {'contacts': {}}
    store = StateStore('state/replied_state.json')
    audit = AuditLogger(cfg['log']['audit_file'])
    ai = None if baseline else AIClient(cfg)
    session = BrowserSession(cfg, headless=True)
    cycle = 0
    try:
        await session.start()
        chat = PrivateChat(session.page)
        await chat.goto_chat()
        await check_login(chat)
        while True:
            if not baseline and STOP.exists():
                break
            cfg = load_config('config/config.json')
            if not baseline and not cfg['reply']['enabled']:
                break
            cycle += 1
            cycle_started = time.monotonic()
            if await chat.login_state(fast=True) != 'ok':
                await check_login(chat)
            rows = await chat.list_conversations()
            private = scoped_candidates(rows, cfg, registry)
            if not baseline and cfg['reply'].get('images', {}).get('enabled', False):
                active_header = await chat._right_header_name()
                active_rows = [row for row in private if row['title'] == active_header]
                if len(active_rows) == 1:
                    latest = await chat.read_messages(limit=1)
                    msg = latest[0] if latest else {}
                    source = msg.get('img_src') if msg.get('kind') == 'image' and not msg.get('from_me') else ''
                    active_rows[0]['active_image_key'] = text_fingerprint(source) if source else ''
            due = private if baseline else incoming_candidates(private, registry)
            due = due if baseline else retry_ready(due, registry)
            write_json(REGISTRY, registry)
            stats = {'replied': 0, 'skipped': 0, 'errors': 0, 'enrolled': 0}
            for row in due:
                if not baseline and STOP.exists():
                    break
                name = row['title']
                try:
                    known = registry['contacts'].get(name)
                    if not known or baseline:
                        identity = await chat.open_friend({'name': name, 'douyin_id': known['douyin_id'] if known else ''}, exact=True)
                        account = str(identity.get('unique_id') or identity.get('short_id') or '').strip()
                        if not account or display_name_key(identity.get('nickname', '')) != display_name_key(name) or await chat._right_header_name() != name:
                            raise DouyinPageError('无法将账号身份与会话标题对应，跳过')
                        known = {'name': name, 'douyin_id': account, 'enabled': True}
                        registry['contacts'][name] = known
                        stats['enrolled'] += 1
                        if baseline:
                            messages = await chat.read_messages(limit=8)
                            decision = decide_reply(friend=name, messages=messages, friend_state={}, reply_cfg=cfg['reply'])
                            store.update(account, last_replied_fp=decision.fingerprint,
                                baseline_at=datetime.now().astimezone().isoformat())
                            continue
                    result = await handle_friend(chat=chat, cfg=cfg, friend=known,
                        store=store, audit=audit, ai=ai, dry_run=False)
                    key = 'replied' if result['action'] == 'replied' else 'errors' if result['action'] == 'error' else 'skipped'
                    stats[key] += 1
                    if key == 'errors':
                        delay = defer_failure(registry, name, base_delay=result.get('retry_base_seconds', 60))
                        logger.warning('%s: %s; retry in %ss', name, result['reason'], delay)
                    elif defer_rate_limit(registry, name, result.get('reason', '')):
                        logger.info('%s: %s; retained in queue, recheck in 60s', name, result['reason'])
                    else:
                        registry.get('retry_failures', {}).pop(name, None)
                        if '等待后重新检查' not in result.get('reason', '') and '生成期间聊天发生变化' not in result.get('reason', ''):
                            registry['pending_contacts'] = [n for n in registry.get('pending_contacts', []) if n != name]
                    write_json(REGISTRY, registry)
                except Exception as error:
                    stats['errors'] += 1
                    delay = defer_failure(registry, name)
                    logger.warning('%s: %s; retry in %ss', name, error, delay)
            write_json(REGISTRY, registry)
            duration = round(time.monotonic() - cycle_started, 2)
            state = {'mode': 'baseline' if baseline else 'running', 'pid': os.getpid(), 'cycle': cycle,
                'cycle_seconds': duration,
                'updated_at': datetime.now().astimezone().isoformat(), 'private_visible': len(private),
                'excluded_group_or_unknown': len(rows) - len(private), 'registered': len(registry['contacts']), **stats}
            write_json(STATUS, state)
            logger.info('cycle=%s private=%s excluded=%s replied=%s errors=%s baseline=%s duration=%.1fs',
                cycle, len(private), len(rows)-len(private), stats['replied'], stats['errors'], baseline, duration)
            if baseline:
                return
            if stats['errors'] >= max(1, len(private)):
                raise RuntimeError('All private-conversation checks failed; stopped for inspection.')
            for _ in range(int(cfg['poll'].get('idle_seconds', 3))):
                if STOP.exists():
                    break
                await asyncio.sleep(1)
        write_json(STATUS, {'mode': 'stopped', 'updated_at': datetime.now().astimezone().isoformat()})
    except Exception as error:
        write_json(STATUS, {'mode': 'error', 'error': str(error), 'updated_at': datetime.now().astimezone().isoformat()})
        raise
    finally:
        await session.stop()

if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser()
    parser.add_argument('--baseline', action='store_true')
    args = parser.parse_args()
    Path('state').mkdir(exist_ok=True)
    setup_runtime_logging('logs/auto-replies.log')
    with Path('state/all-private.lock').open('a+b') as lock:
        lock.seek(0)
        if not lock.read(1):
            lock.write(b'0')
            lock.flush()
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        try:
            asyncio.run(run(args.baseline))
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
