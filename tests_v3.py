from types import SimpleNamespace as NS
import queue, tempfile,asyncio
import max_downloader_gui as m
from media_checks import *
from aiohttp import web
import releases
from unittest.mock import patch
async def run():
    check_runtime()
    lo,hi=interval(PERIODS[4],'01.12.2026','02.12.2026')
    assert [in_period(t,lo,hi) for t in (lo-1,lo,hi-1,hi)]==[False,True,True,False]
    for i,n in [(0,1),(1,1),(2,7),(3,30)]:
        l,h=interval(PERIODS[i])
        assert (datetime.fromtimestamp(h/1000)-datetime.fromtimestamp(l/1000)).days==n
    assert interval(PERIODS[5])==(None,None)
    with tempfile.TemporaryDirectory() as td:
        base=Path(td)
        img=base/'test.webp'
        Image.new('RGB',(100,80)).save(img)
        calls=[]
        async def handler(req):
            calls.append(1)
            if len(calls)==1:return web.Response(status=503)
            if len(calls)==2:return web.Response(body=b'<html>error</html>')
            return web.Response(body=img.read_bytes())
        app=web.Application()
        app.router.add_get('/',handler)
        runner=web.AppRunner(app)
        await runner.setup()
        site=web.TCPSite(runner,'127.0.0.1',0)
        await site.start()
        photo=m.PhotoAttachment.model_construct(photo_id=1,width=100,height=80,base_url='http://127.0.0.1:%s/'%runner.addresses[0][1])
        async def fetch_history(**kw):
            return [NS(time=t,id=i,attaches=[photo]) for i,t in enumerate([hi,lo,lo-1])]
        obj=NS(lo=lo,hi=hi,only_photo=True,worker_events=queue.Queue(),walk_message_attachments=lambda msg:m.WizardApp.walk_message_attachments(None,msg))
        async def go():
            stats,out=await m.WizardApp.download_chat(obj,NS(fetch_history=fetch_history),NS(id=1,title='Test'),base)
            assert stats.found==1 and stats.failed==0,stats
            return stats,next((out/'Photos').glob('*.webp'))
        first,f=await go()
        assert first.downloaded==1 and len(calls)==3
        assert (await go())[0].skipped==1 and len(calls)==3
        f.unlink()
        assert (await go())[0].downloaded==1
        f.write_bytes(b'bad')
        assert (await go())[0].downloaded==1 and len(calls)==5
        assert not list(base.rglob('*.part'))
        await runner.cleanup()
        print('PASS periods, range, retry, invalid image, disk, duplicates, restore, repair')
        raw=Path('release/update.json').read_text()
        releases.verify(raw)
        try:releases.verify(raw.replace('MAX_INVALID','') if False else raw.replace('"sha256":', '"sha256":"00", "old":'))
        except Exception:pass
        else:raise AssertionError()
        print('PASS signature, tamper rejection')
asyncio.run(run())
