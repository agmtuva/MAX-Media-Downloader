import asyncio,hashlib,os,re,tempfile
from datetime import datetime,date,timedelta,time
from pathlib import Path
import aiohttp
from PIL import Image
PERIODS=("Сегодня","Вчера","Последние 7 дней","Последние 30 дней","Диапазон дат","За всё время")
def interval(mode,left='',right=''):
    today=date.today()
    i=PERIODS.index(mode)
    if i==5:return None,None
    if i==4:
        start,end=[datetime.strptime(v.strip(),"%d.%m.%Y").date() for v in (left,right)]
        if start>end:raise ValueError()
    else:
        start=today-timedelta(days=[0,1,6,29][i])
        end=start if i==1 else today
    return tuple(int(datetime.combine(d,time.min).timestamp()*1000) for d in (start,end+timedelta(days=1)))
def in_period(t,lo,hi):
    return lo is None or (t is not None and lo<=t<hi)
def checksum(path):
    with path.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def reason(e):
    if isinstance(e,aiohttp.ClientResponseError):return f'HTTP {e.status}'
    if isinstance(e,aiohttp.ClientError):return type(e).__name__
    return type(e).__name__+' '+re.sub(r'https?://\S+','[URL]',str(e))[:180] if isinstance(e,OSError) else type(e).__name__
def validate(p,size,dims):
    length=p.stat().st_size
    if not length or (size and size!=length):raise IOError('Неверный размер файла')
    if dims:
        with Image.open(p) as im:
            im.verify()
        with Image.open(p) as im:
            if min(dims)>0 and any(x<y for x,y in zip(sorted(im.size),sorted(dims))):
                raise IOError(f'Миниатюра {im.size}, ожидалось {dims}')
            im.load()
    return length
def valid(p,size,dims,row):
    try:
        if not p.is_file():return False
        validate(p,size or row.get('bytes'),dims)
        return not row.get('sha256') or checksum(p)==row['sha256']
    except Exception:return False
async def save_media(session,url,dest,expected_size=None,dims=None):
    dest.parent.mkdir(parents=True,exist_ok=True)
    for i in range(3):
        tmp=None
        try:
            async with session.get(url,timeout=aiohttp.ClientTimeout(total=None,sock_connect=15,sock_read=60)) as r:
                if r.status!=200:
                    r.raise_for_status()
                    raise IOError(f'HTTP {r.status}')
                if r.content_type in ('text/html','application/json'):raise IOError('Сервер вернул страницу вместо файла')
                with tempfile.NamedTemporaryFile(dir=dest.parent,suffix='.part',delete=False) as f:
                    tmp=Path(f.name)
                    async for chunk in r.content.iter_chunked(262144):f.write(chunk)
                    f.flush()
                    os.fsync(f.fileno())
            length=validate(tmp,expected_size,dims)
            if dims:
                with Image.open(tmp) as img:
                    ext={'JPEG':'.jpg','PNG':'.png','WEBP':'.webp','GIF':'.gif','AVIF':'.avif','BMP':'.bmp'}.get(img.format)
                    if not ext:raise IOError('Неизвестный формат фото')
                dest=dest.with_suffix(ext)
            os.replace(tmp,dest)
            if dest.stat().st_size!=length:raise IOError('Ошибка записи')
            return length,dest
        except Exception:
            if i==2:raise
            await asyncio.sleep(.5*(2**i))
        finally:
            if tmp:tmp.unlink(missing_ok=True)
def check_runtime():
    with tempfile.TemporaryDirectory() as d:
        p=Path(d)/'check.jpg'
        Image.new('RGB',(16,16)).save(p)
        validate(p,None,(16,16))
        if not in_period(int(datetime.now().timestamp()*1000),*interval(PERIODS[0])):raise RuntimeError()

async def named_chats(c):
    chats=list({x.id:x for x in [*list(c.chats or []),*list(await c.fetch_chats() or [])]}.values())
    peers={}
    for x in chats:
        if x.title or 'DIALOG' not in str(x.type).upper():continue
        others=set(x.participants or {})-{c.me.contact.id}
        if len(others)==1:peers[others.pop()]=x
    users={k:c.get_cached_user(k) for k in peers}
    missing=[k for k in peers if not users[k]]
    for i in range(0,len(missing),50):
        try:users.update({u.id:u for u in await c.fetch_users(missing[i:i+50])})
        except Exception:continue
    for k,u in users.items():
        if u and u.names:
            n=u.names[0]
            peers[k].title=n.name or ' '.join(filter(None,[n.first_name,n.last_name]))
    return chats
