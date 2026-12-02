import json
import shutil
import threading
import time
import urllib.request
import urllib.error
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

import app
import core


@pytest.fixture
def client():
    server = app.make_server(0)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    base = f'http://127.0.0.1:{server.server_address[1]}'
    def req(path, data=None, token=True, origin=None, host=None, status=200):
        headers = {'Content-Type': 'application/json'}
        if token: headers['X-Token'] = app.TOKEN
        if origin: headers['Origin'] = origin
        if host: headers['Host'] = host
        r = urllib.request.Request(base + path, headers=headers, data=None if data is None else json.dumps(data).encode())
        try:
            with urllib.request.urlopen(r, timeout=8) as f:
                assert f.status == status
                return json.loads(f.read()) if 'application/json' in f.headers['Content-Type'] else f.read()
        except urllib.error.HTTPError as e:
            assert e.code == status, (e.code, e.read())
    yield req
    server.shutdown(); server.server_close(); t.join(timeout=5)


def photo(path):
    a = np.zeros((96,128,3), dtype=np.uint8)
    a[:,:64] = [60,110,210]; a[:,64:] = [160,210,70]; a[16:32,24:96] = [220,50,100]
    Image.fromarray(a).save(path)


def find(client, a, refs=None, mode='exact'):
    j = client('/api/find', {'a':str(a), 'scope':'cross' if refs else 'within', 'refs':[str(r) for r in refs or []], 'mode':mode, 'level':1})['job']
    deadline = time.monotonic()+10
    while time.monotonic()<deadline:
        s=client('/api/job?id='+j)
        if s['state']=='done': return j,client('/api/result?id='+j)['clusters']
        assert s['state']=='running', s
        time.sleep(.02)
    raise AssertionError('job timeout')


def test_free_ui_and_local_security(client):
    html=client('/').decode()
    assert '全部功能开放' in html and '相似视频' in html and '和其他文件夹对比' in html
    for s in ('升级 Pro','¥37.80','/api/pro/','激活码','showPro','refreshPro'):
        assert s not in html
    client('/api/caps',token=False,status=401)
    client('/api/caps',origin='https://example.com',status=403)
    client('/',host='example.com',status=403)
    client('/api/pro/status',status=404)
    client('/api/pro/auth',{},status=404)


def test_cull_move_undo_resume(client,tmp_path):
    photo(tmp_path/'a.jpg'); photo(tmp_path/'b.jpg')
    c=client('/api/cull/open',{'folder':str(tmp_path)})
    g=c['items'][0]['gid']; job=c['job']
    client('/api/cull/decide',{'job':job,'gid':g,'action':'bad'},status=400)
    client('/api/cull/decide',{'job':job,'gid':g,'action':'reject'})
    assert not (tmp_path/'a.jpg').exists() and (tmp_path/'不要/a.jpg').is_file()
    client('/api/cull/undo',{'job':job}); assert (tmp_path/'a.jpg').is_file()
    client('/api/cull/decide',{'job':job,'gid':g,'action':'keep'})
    assert len(client('/api/cull/open',{'folder':str(tmp_path)})['items'])==1


def test_exact_move_undo_and_keeper(client,tmp_path):
    photo(tmp_path/'a.jpg'); shutil.copy2(tmp_path/'a.jpg',tmp_path/'b.jpg')
    j,c=find(client,tmp_path); assert len(c)==1
    ids=[g['gid'] for g in c[0]['a']]
    client('/api/apply',{'job':j,'ids':[ids[1]],'mode':'delete'},status=400)
    assert client('/api/apply',{'job':j,'ids':ids})['skipped']==2
    r=client('/api/apply',{'job':j,'ids':[ids[1]]})
    assert r['done']==1 and (tmp_path/'不要/b.jpg').is_file()
    client('/api/undo',{'job':j,'token':r['token']}); assert (tmp_path/'b.jpg').is_file()


def test_multi_reference_read_only(client,tmp_path):
    a,r1,r2=[tmp_path/x for x in ('a','r1','r2')]
    for d in (a,r1,r2):d.mkdir()
    photo(a/'one.jpg'); shutil.copy2(a/'one.jpg',r1/'ref.jpg'); shutil.copy2(a/'one.jpg',r2/'ref.jpg')
    before={f:f.read_bytes() for f in (r1/'ref.jpg',r2/'ref.jpg')}
    j,c=find(client,a,[r1,r2]); assert len(c)==1 and len(c[0]['ref'])==2
    x=client('/api/apply',{'job':j,'ids':[c[0]['a'][0]['gid']]+[g['gid'] for g in c[0]['ref']]})
    assert x['done']==1
    assert all(f.read_bytes()==b for f,b in before.items())
    assert set(r1.iterdir())=={r1/'ref.jpg'} and set(r2.iterdir())=={r2/'ref.jpg'}
    client('/api/undo',{'job':j,'token':x['token']});assert (a/'one.jpg').is_file()


def test_empty_reference_does_not_fall_back(client,tmp_path):
    a=tmp_path/'a';r=tmp_path/'r';a.mkdir();r.mkdir();photo(a/'one.jpg');shutil.copy2(a/'one.jpg',a/'two.jpg')
    for m in ('exact','similar','video'):assert find(client,a,[r],m)[1]==[]
    client('/api/find',{'a':str(a),'scope':'cross','refs':[str(a)],'mode':'exact'},status=400)


def test_similar_photos(client,tmp_path):
    photo(tmp_path/'a.jpg'); im=Image.open(tmp_path/'a.jpg'); im.resize((64,48)).save(tmp_path/'b.jpg',quality=72)
    j,c=find(client,tmp_path,mode='similar'); assert len(c)==1 and len(c[0]['a'])==2


def test_video_duplicates(client,tmp_path):
    cv2=pytest.importorskip('cv2')
    f=tmp_path/'a.avi'; w=cv2.VideoWriter(str(f),cv2.VideoWriter_fourcc(*'MJPG'),10,(96,64))
    assert w.isOpened()
    for i in range(30):
        img=np.zeros((64,96,3),np.uint8);img[:,:48]=[40,100,150];img[:,48:]=[170,100,60];cv2.rectangle(img,(i,10),(i+15,24),(200,200,60),-1);w.write(img)
    w.release();shutil.copy2(f,tmp_path/'b.avi')
    j,c=find(client,tmp_path,mode='video'); assert len(c)==1 and len(c[0]['a'])==2
    assert find(client,tmp_path,mode='exact')[1]


def test_live_group_moves_together(tmp_path):
    photo(tmp_path/'a.jpg'); (tmp_path/'a.mov').write_bytes(b'placeholder video');(tmp_path/'a.xmp').write_bytes(b'metadata')
    g=core.scan(str(tmp_path))[0];assert g.label=='LIVE' and len(g.files)==3
    moves=core.move_group(g);assert len(moves)==3 and all(Path(d).is_file() for _,d in moves)
    core.restore(moves);assert all(Path(s).is_file() for s,_ in moves)


def test_reject_symlink_blocked(tmp_path):
    root=tmp_path/'root';root.mkdir();out=tmp_path/'outside';out.mkdir();photo(root/'a.jpg');(root/'不要').symlink_to(out,target_is_directory=True)
    with pytest.raises(ValueError):core.move_group(core.scan(str(root))[0])
    assert (root/'a.jpg').is_file() and not list(out.iterdir())
