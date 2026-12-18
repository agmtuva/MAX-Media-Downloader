from pathlib import Path
import hashlib,os,json,sys
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.serialization import load_pem_private_key
p=Path(os.environ['LOCALAPPDATA'])/'MaxMediaBuild'/'signing.pem'
p.parent.mkdir(exist_ok=True)
if not p.exists():
    key=Ed25519PrivateKey.generate()
    with p.open('xb') as f:f.write(key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption()))
key=load_pem_private_key(p.read_bytes(),None)
Path('release_key.py').write_text('PUBLIC='+repr(key.public_key().public_bytes_raw().hex()),'ascii')
if '--sign' in sys.argv:
    import releases
    v='.'.join(map(str,releases.VERSION))
    h=hashlib.sha256(Path('release/MAX-Media-Downloader.exe').read_bytes()).hexdigest()
    sig=key.sign(('MAX3:'+v+':'+h).encode()).hex()
    raw=json.dumps(dict(version=v,sha256=h,signature=sig))
    releases.verify(raw)
    Path('release/update.json').write_text(raw,'ascii')
    print(h)
