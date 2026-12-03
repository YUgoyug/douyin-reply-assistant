"""Publish the HTTPS hostname reported by the authenticated SSH tunnel."""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

root=Path(__file__).resolve().parents[1]
os.chdir(root)
(root/'state/phone-watch.pid').write_text(str(os.getpid()))
last=''
while True:
    try:
        for line in (root/'logs/phone-ssh.out.log').read_text(encoding='utf-8-sig',errors='replace').splitlines():
            try: event=json.loads(line)
            except ValueError: continue
            if event.get('type')!='run.localhost.tunnel.registered': continue
            address=event.get('data',{}).get('address','')
            if not re.fullmatch(r'[a-z0-9-]+\.app\.lhr\.life',address): continue
            last_url='https://'+address
        if 'last_url' in locals() and last_url!=last:
            temp=root/'state/phone-public.watch.tmp'
            temp.write_text(json.dumps({'url':last_url,'provider':'localhost.run'}),encoding='utf-8')
            os.replace(temp,root/'state/phone-public.json')
            subprocess.run([sys.executable,str(root/'src/export_phone_access.py')],cwd=root,check=True,
                           creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            last=last_url
    except (OSError,subprocess.SubprocessError):
        pass
    time.sleep(3)
