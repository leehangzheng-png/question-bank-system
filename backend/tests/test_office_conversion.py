"""Legacy Word admission and owned conversion files, without an Office installation."""
from io import BytesIO
from pathlib import Path
import struct
import subprocess
import sys
import threading
from types import SimpleNamespace

from docx import Document
import pytest

from app.exceptions import BadRequestError
from app.services.upload_format import validate_smart_doc_upload


def legacy_word(stream_name='WordDocument'):
    """Tiny CFB3 with one regular stream; sufficient for format admission, not rendering."""
    free, end, fat_mark = 0xffffffff, 0xfffffffe, 0xfffffffd
    header = bytearray(512);header[:8] = bytes.fromhex('d0cf11e0a1b11ae1')
    struct.pack_into('<HHHHH',header,24,0x3e,3,0xfffe,9,6)
    struct.pack_into('<IIIIIIIII',header,40,0,1,0,0,4096,end,0,end,0)
    struct.pack_into('<109I',header,76,9,*([free]*108))
    directory = bytearray(512)
    for offset,name,kind,child,start,size in ((0,'Root Entry',5,1,end,0),(128,stream_name,2,free,1,4096)):
        encoded = (name+'\0').encode('utf-16le');directory[offset:offset+len(encoded)] = encoded
        struct.pack_into('<HBBIII',directory,offset+64,len(encoded),kind,1,free,free,child)
        struct.pack_into('<IQ',directory,offset+116,start,size)
    fat = [end,*range(2,9),end,fat_mark]+[free]*118
    return bytes(header)+bytes(directory)+b'\xec\xa5'+b'\0'*4094+struct.pack('<128I',*fat)


def test_smart_doc_admits_a_word_ole_container():
    assert validate_smart_doc_upload('source.doc',legacy_word()) == 'doc'


def test_engine_availability_matches_the_unavailable_hint(monkeypatch,tmp_path):
    """能力判断与报错同源：测试按 engine_available() 跳过，产品按它拒绝转换。"""
    from app.services import office_conversion as office
    monkeypatch.setattr(office.settings,'OFFICE_CONVERTER_PATH',str(tmp_path/'missing'/'soffice.com'))
    assert office.engine_available() is False
    with pytest.raises(BadRequestError) as error:
        office.resolve_engine()
    assert 'setup_office_runtime.ps1' in error.value.detail


@pytest.mark.parametrize('content', [b'not Word',legacy_word('Workbook'),bytes.fromhex('d0cf11e0a1b11ae1')])
def test_legacy_extension_does_not_admit_arbitrary_binary(content):
    with pytest.raises(BadRequestError):
        validate_smart_doc_upload('source.doc',content)


def converted_bytes():
    doc = Document();doc.add_paragraph('1. 转换后的原题')
    out=BytesIO();doc.save(out);return out.getvalue()


def test_conversion_owns_unique_profile_and_does_not_change_source(tmp_path,monkeypatch):
    from app.services import office_conversion as office
    source=tmp_path/'原卷.doc';data=legacy_word();source.write_bytes(data)
    engine=tmp_path/'soffice.com';engine.write_bytes(b'')
    monkeypatch.setattr(office,'resolve_engine',lambda:engine)
    roots=[]
    def run(engine,work,timeout):
        roots.append(work)
        assert (work/'source.doc').read_bytes()==data
        config=(work/'profile/user/registrymodifications.xcu').read_text(encoding='utf-8')
        assert 'DisableMacrosExecution' in config and '<value>true</value>' in config
        assert 'MacroSecurityLevel' in config and '<value>3</value>' in config
        assert (work/'output').is_dir()
        (work/'output/source.docx').write_bytes(converted_bytes())
    monkeypatch.setattr(office,'run_office',run)
    for _ in range(2):
        with office.converted_docx(source) as output:
            assert output.exists() and Document(output).paragraphs[0].text=='1. 转换后的原题'
            assert source.read_bytes()==data
        assert not output.exists()
    assert roots[0]!=roots[1] and all(not root.exists() for root in roots)


@pytest.mark.parametrize('failure',['no_output','bad_output','timeout'])
def test_failed_conversion_cleans_owned_work_and_returns_fixed_hint(tmp_path,monkeypatch,failure):
    from app.services import office_conversion as office
    source=tmp_path/'original.doc';source.write_bytes(legacy_word())
    engine=tmp_path/'soffice.com';engine.write_bytes(b'')
    monkeypatch.setattr(office,'resolve_engine',lambda:engine)
    roots=[]
    def run(engine,work,timeout):
        roots.append(work)
        if failure=='timeout':raise subprocess.TimeoutExpired('private source path',timeout)
        if failure=='bad_output':(work/'output/source.docx').write_bytes(b'not a docx')
    monkeypatch.setattr(office,'run_office',run)
    with pytest.raises(BadRequestError) as error:
        with office.converted_docx(source):
            pytest.fail('invalid conversion cannot publish a document')
    assert 'private source path' not in error.value.detail
    assert all(not root.exists() for root in roots)
    assert source.read_bytes()==legacy_word()


def test_cleanup_failure_pauses_conversion_with_a_fixed_error(tmp_path,monkeypatch):
    from app.services import office_conversion as office
    source=tmp_path/'original.doc';source.write_bytes(legacy_word())
    engine=tmp_path/'soffice.com';engine.write_bytes(b'')
    slot=threading.BoundedSemaphore(1)
    monkeypatch.setattr(office,'_SLOT',slot)
    monkeypatch.setattr(office,'resolve_engine',lambda:engine)
    def run(engine,work,timeout):
        (work/'output/source.docx').write_bytes(converted_bytes())
    def denied(path):
        raise OSError('private source location')
    monkeypatch.setattr(office,'run_office',run)
    monkeypatch.setattr(office,'shutil',SimpleNamespace(rmtree=denied))
    with pytest.raises(office.OfficeRuntimeSafetyError) as error:
        with office.converted_docx(source):
            pass
    assert 'private source location' not in error.value.detail
    assert not slot.acquire(blocking=False)


@pytest.mark.skipif(sys.platform!='win32',reason='native Windows Job integration')
def test_conversion_timeout_kills_its_descendant_process(tmp_path,monkeypatch):
    from app.services import office_conversion as office
    from app.services.export_tasks.runtime_windows import WindowsProcess
    worker=tmp_path/'probe.py'
    worker.write_text('''import sys,subprocess,time
from pathlib import Path
if sys.stdin.buffer.read(1)!=b'G':raise SystemExit(125)
child=subprocess.Popen([sys.executable,'-I','-S','-c','import time;time.sleep(30)'],creationflags=0x08000000)
(Path(sys.argv[1])/'child.pid').write_text(str(child.pid))
time.sleep(30)
''',encoding='utf-8')
    monkeypatch.setattr(office,'_WORKER',worker)
    with pytest.raises(subprocess.TimeoutExpired):
        office.run_office(Path(sys.executable),tmp_path,1)
    pid=int((tmp_path/'child.pid').read_text())
    child=WindowsProcess.open(pid,can_terminate=False)
    if child is not None:
        try:
            assert not child.alive()
        finally:
            child.close()
