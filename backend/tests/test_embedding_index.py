"""Independent instances exercise real derived SQLite cache files."""
import hashlib
import asyncio
import sqlite3
import struct
import pytest

def key(value): return hashlib.sha256(str(value).encode()).hexdigest()

@pytest.fixture
def index(tmp_path):
    from app.services.embedding_index import EmbeddingIndex
    return EmbeddingIndex(tmp_path/'derived.sqlite3')

async def test_restart_reuses_more_than_fifo_capacity(index):
    from app.services.embedding_index import EmbeddingIndex
    identity=key('model'); token=await index.claim(identity)
    entries={key(i):[1.0,0.0] for i in range(2101)}
    assert await index.put(identity,token,entries,2)
    await index.release(identity,token)
    restarted=EmbeddingIndex(index.path)
    for start in range(0,2101,256):
        batch=list(entries)[start:start+256]
        assert await restarted.read(batch,2)=={k:entries[k] for k in batch}

async def test_versions_and_model_accounts_are_distinct(index):
    identity=key('model'); token=await index.claim(identity)
    await index.put(identity,token,{key('old-input'):[1,0],key('new-input'):[0,1]},2)
    assert await index.read([key('old-input'),key('new-input'),key('different-model')],2)=={
        key('old-input'):[1,0],key('new-input'):[0,1]}

async def test_shared_lease_excludes_other_instances_and_fences_old_publish(index,monkeypatch):
    from app.services import embedding_index as module
    other=module.EmbeddingIndex(index.path)
    clock=[1000.0];monkeypatch.setattr(module,'_time',lambda:clock[0])
    identity=key('model'); first=await index.claim(identity)
    assert first and await other.claim(identity) is None
    clock[0]+=31
    second=await other.claim(identity)
    assert second and second!=first
    assert not await index.put(identity,first,{key('late'):[1,0]},2)
    await index.release(identity,first)
    assert await other.put(identity,second,{key('fresh'):[0,1]},2)
    assert await other.read([key('late'),key('fresh')],2)=={key('fresh'):[0,1]}

async def test_failure_cooldown_is_shared_and_recovers(index,monkeypatch):
    from app.services import embedding_index as module
    clock=[1000.0];monkeypatch.setattr(module,'_time',lambda:clock[0])
    identity=key('model'); token=await index.claim(identity)
    await index.release(identity,token,failed=True)
    assert await module.EmbeddingIndex(index.path).claim(identity) is None
    clock[0]+=31
    assert await index.claim(identity)

@pytest.mark.parametrize('corruption',[b'broken','12345678',struct.pack('<2f',float('nan'),1),b'\0'*8],ids=['bytes','text','nan','zero'])
async def test_expired_and_corrupt_vectors_are_cache_misses(index,monkeypatch,corruption):
    from app.services import embedding_index as module
    clock=[1000.0];monkeypatch.setattr(module,'_time',lambda:clock[0])
    identity=key('model');token=await index.claim(identity)
    await index.put(identity,token,{key('short'):[1,0],key('corrupt'):[0,1]},2,ttl=2)
    with sqlite3.connect(index.path) as db:
        db.execute('UPDATE vectors SET vector=? WHERE key=?',(corruption,key('corrupt')))
    assert await index.read([key('short'),key('corrupt')],2)=={key('short'):[1,0]}
    assert await index.read([key('short')],3)=={}
    clock[0]+=3
    assert await index.read([key('short')],2)=={}

async def test_entry_limit_and_delete_journal_are_enforced(tmp_path):
    from app.services.embedding_index import EmbeddingIndex
    index=EmbeddingIndex(tmp_path/'bounded.db',max_entries=2)
    identity=key('model');token=await index.claim(identity)
    await index.put(identity,token,{key(i):[1,0] for i in range(4)},2)
    with sqlite3.connect(index.path) as db:
        assert db.execute('SELECT COUNT(*) FROM vectors').fetchone()[0]==2
        assert db.execute('PRAGMA journal_mode').fetchone()[0]=='delete'
    assert not index.path.with_name(index.path.name+'-wal').exists()

async def test_wrong_schema_is_not_replaced(tmp_path):
    from app.services.embedding_index import EmbeddingIndex,IndexUnavailable
    path=tmp_path/'unrecognized.db'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE retain(value TEXT)');db.execute("INSERT INTO retain VALUES('keep')")
    with pytest.raises(IndexUnavailable): await EmbeddingIndex(path).claim(key('model'))
    with sqlite3.connect(path) as db: assert db.execute('SELECT * FROM retain').fetchall()==[('keep',)]

async def test_disk_budget_rejects_without_unbounded_growth(tmp_path):
    from app.services.embedding_index import EmbeddingIndex,IndexUnavailable
    path=tmp_path/'tiny.db'
    with pytest.raises(IndexUnavailable): await EmbeddingIndex(path,max_bytes=4096).claim(key('model'))
    assert path.stat().st_size<=4096

async def test_concurrent_first_open_has_one_owner_without_partial_schema(tmp_path):
    from app.services.embedding_index import EmbeddingIndex,IndexUnavailable
    instances=[EmbeddingIndex(tmp_path/'race.db') for _ in range(16)]
    results=await asyncio.gather(*(instance.claim(key('model')) for instance in instances),return_exceptions=True)
    # A bounded busy timeout may fall back; an observed half-schema must not.
    assert all(not isinstance(item,BaseException) or
        (isinstance(item,IndexUnavailable) and str(item)=='Embedding index unavailable') for item in results),results
    assert len([item for item in results if isinstance(item,str)])==1

async def test_lease_expiring_during_write_rolls_back_publication(index,monkeypatch):
    from app.services import embedding_index as module
    clock=[1000.0];monkeypatch.setattr(module,'_time',lambda:clock[0])
    identity=key('model');token=await index.claim(identity)
    original=index._connect
    def connect():
        db=original()
        db.create_function('expire_lease',0,lambda:clock.__setitem__(0,clock[0]+31) or 0)
        return db
    monkeypatch.setattr(index,'_connect',connect)
    with sqlite3.connect(index.path) as db:
        db.execute('CREATE TRIGGER expire AFTER INSERT ON vectors BEGIN SELECT expire_lease(); END')
    assert not await index.put(identity,token,{key('too-late'):[1,0]},2)
    assert await index.read([key('too-late')],2)=={}

async def test_other_process_reads_vectors_but_cannot_take_active_lease(index):
    import subprocess
    import sys
    import json
    identity=key('model');token=await index.claim(identity)
    await index.put(identity,token,{key('source'):[1,0]},2)
    code="""import asyncio,json,sys
from app.services.embedding_index import EmbeddingIndex
async def main():
 index=EmbeddingIndex(sys.argv[1])
 print(json.dumps({'claim':await index.claim(sys.argv[2]),'vectors':await index.read([sys.argv[3]],2)}))
asyncio.run(main())
"""
    result=await asyncio.to_thread(subprocess.run,[sys.executable,'-c',code,str(index.path),identity,key('source')],
        capture_output=True,text=True,timeout=15,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    assert result.returncode==0,result.stderr
    assert json.loads(result.stdout)=={'claim':None,'vectors':{key('source'):[1,0]}}
