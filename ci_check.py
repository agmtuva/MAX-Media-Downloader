import os,json,base64,urllib.request,re,hashlib
from pathlib import Path
from packaging.version import Version
from cryptography.hazmat.primitives.serialization import load_pem_private_key
def get(url,auth=False):
    h={'User-Agent':'max-media-build'}
    if auth:h['Authorization']='Bearer '+os.environ['GH_TOKEN']
    with urllib.request.urlopen(urllib.request.Request(url,headers=h),timeout=30) as r:return json.load(r)
if __name__=='__main__':
    latest=get('https://pypi.org/pypi/maxapi-python/json')['info']['version']
    if Version(latest).is_prerelease:raise SystemExit('Prerelease skipped')
    rel=get('https://api.github.com/repos/agmtuva/MAX-Media-Downloader/releases/latest',True)
    m=re.search(r'PyMax: ([\d.]+)',rel.get('body') or '')
    needed=not m or Version(latest)>Version(m.group(1))
    with open(os.environ['GITHUB_OUTPUT'],'a') as f:f.write('build='+str(needed).lower()+'\nversion='+latest+'\n')
