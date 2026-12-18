import json,os,sys,subprocess,threading,hashlib,urllib.request,re
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from release_key import PUBLIC
VERSION=(3,0,0)
ROOT='https://github.com/agmtuva/MAX-Media-Downloader/releases'
def verify(raw):
    obj=json.loads(raw)
    v=obj['version']
    assert re.fullmatch(r'\d{1,6}\.\d{1,6}\.\d{1,6}',v)
    key=Ed25519PublicKey.from_public_bytes(bytes.fromhex(PUBLIC))
    key.verify(bytes.fromhex(obj['signature']),('MAX3:'+v+':'+obj['sha256']).encode())
    return tuple(map(int,v.split('.'))),obj
def read(url,limit):
    with urllib.request.urlopen(url,timeout=6) as response:
        b=response.read(limit+1)
        if len(b)>limit:raise ValueError()
        return b
def child(path,args):
    return subprocess.Popen([str(path),*args],env=dict(os.environ,PYINSTALLER_RESET_ENVIRONMENT='1'))
def probe(path):
    p=child(path,['--self-test'])
    try:return p.wait(timeout=45)==0
    except subprocess.TimeoutExpired:
        p.kill()
        return False
def stage(base):
    try:
        raw=read(ROOT+'/latest/download/update.json',4096)
        ver,obj=verify(raw)
        if ver<=VERSION:return
        v=obj['version']
        if (base/(v+'.bad')).exists():return
        data=read(ROOT+'/download/v'+v+'/MAX-Media-Downloader.exe',120*1024**2)
        if hashlib.sha256(data).hexdigest()!=obj['sha256']:return
        exe=base/(v+'.exe')
        if exe.exists():return
        with exe.open('xb') as f:f.write(data)
        if not probe(exe):
            (base/(v+'.bad')).touch()
            return
        (base/(v+'.json')).write_bytes(raw)
    except Exception:pass
def launch(base):
    if not getattr(sys,'frozen',False):return
    if '--updated' not in sys.argv:
        candidates=[]
        for path in base.glob('*.json'):
            try:
                ver,obj=verify(path.read_bytes())
                if ver>VERSION and not path.with_suffix('.bad').exists() and path.stem==obj['version']:
                    candidates.append((ver,path,obj))
            except Exception:pass
        for _,path,obj in sorted(candidates,reverse=True):
            try:
                exe=path.with_suffix('.exe')
                if hashlib.sha256(exe.read_bytes()).hexdigest()==obj['sha256'] and probe(exe):
                    proc=child(exe,['--updated'])
                    try:proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:sys.exit(0)
                    if proc.returncode==0:sys.exit(0)
            except Exception:pass
            path.with_suffix('.bad').touch()
    threading.Thread(target=stage,args=(base,),daemon=True).start()
