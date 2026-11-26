"""Framed GDI conversion always releases its temporary native resources."""
import ctypes
from types import SimpleNamespace
import pytest
from app.services.word_metafile_gdi import framed_wmf_to_emf
from tests.metafile_fixtures import wmf_line


@pytest.mark.parametrize('failure',[None,'dc','convert','size','read'])
def test_conversion_frame_and_handle_lifecycle(monkeypatch,failure):
    events=[]
    expected=b'X'*88
    def function(name,callback):
        def invoke(*args):
            events.append(name)
            return callback(*args)
        return invoke
    def convert(size,data,dc,frame):
        assert size==len(wmf_line())-22
        assert data.raw[:size]==wmf_line()[22:]
        assert dc==10
        # mm and frame extents precede the aligned native handle field.
        assert list(ctypes.cast(frame,ctypes.POINTER(ctypes.c_int))[:3])==[8,2540,1270]
        return 0 if failure=='convert' else 20
    def read(handle,size,data):
        assert handle==20
        if not size:return 8*1024**2+1 if failure=='size' else len(expected)
        if failure=='read':return 0
        ctypes.memmove(data,expected,size)
        return size
    gdi=SimpleNamespace(CreateCompatibleDC=function('dc',lambda _:0 if failure=='dc' else 10),
        DeleteDC=function('delete_dc',lambda _:1),SetWinMetaFileBits=function('convert',convert),
        GetEnhMetaFileBits=function('read',read),DeleteEnhMetaFile=function('delete_metafile',lambda _:1))
    monkeypatch.setattr(ctypes,'WinDLL',lambda *args,**kwargs:gdi,raising=False)
    if failure:
        with pytest.raises((OSError,ValueError)):framed_wmf_to_emf(wmf_line(),144,72,144)
    else:
        assert framed_wmf_to_emf(wmf_line(),144,72,144)==expected
    assert events.count('delete_dc')==(0 if failure=='dc' else 1)
    assert events.count('delete_metafile')==(0 if failure in ('dc','convert') else 1)


@pytest.mark.parametrize('width,height,dpi',[(0,1,144),(65536,1,144),(1,65536,144),(1,1,0)])
def test_native_size_guard_precedes_loading_gdi(monkeypatch,width,height,dpi):
    monkeypatch.setattr(ctypes,'WinDLL',lambda *a,**kw:pytest.fail('No native calls for invalid size'),raising=False)
    with pytest.raises(ValueError):framed_wmf_to_emf(wmf_line(),width,height,dpi)
