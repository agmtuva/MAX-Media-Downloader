import os,base64,json,hashlib
from pathlib import Path
from cryptography.hazmat.primitives.serialization import load_pem_private_key
import releases
key=load_pem_private_key(base64.b64decode(os.environ['MAX_SIGNING_KEY']),None)
v='.'.join(map(str,releases.VERSION))
h=hashlib.sha256(Path('release/MAX-Media-Downloader.exe').read_bytes()).hexdigest()
raw=json.dumps(dict(version=v,sha256=h,signature=key.sign(('MAX3:'+v+':'+h).encode()).hex()))
releases.verify(raw)
Path('release/update.json').write_text(raw,'ascii')
