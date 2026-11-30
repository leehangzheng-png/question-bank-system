"""Accounting may reach zero before the owned process handles are signaled."""
import sys
from types import SimpleNamespace
from pathlib import Path
import subprocess
import time
import pytest

pytestmark=pytest.mark.skipif(sys.platform!='win32',reason='Windows kernel API contract')


def fake_kernel(monkeypatch, *, pending=False, open_error=False, partial=False):
    from app.services.export_tasks import runtime_windows as native
    state={'frozen':False,'waited':[],'closed':[],'remaining':[],'terminated':False}
    def query(handle,kind,pointer,size,length):
        value=pointer._obj
        if kind==9:
            value.Basic.LimitFlags=0x2208;value.Basic.ActiveProcessLimit=4
            value.JobMemoryLimit=512*1024**2
        elif kind==3:
            assert state['frozen'],'member snapshot must exclude newly spawned processes'
            value.NumberOfAssignedProcesses=3 if partial else 2
            value.NumberOfProcessIdsInList=2
            value.ProcessIdList[0]=101;value.ProcessIdList[1]=102
        elif kind==1:
            value.ActiveProcesses=0  # Native repro: this is not an exit barrier.
        else:pytest.fail('unexpected information class')
        return 1
    def set_limits(handle,kind,pointer,size):
        assert kind==9 and pointer._obj.Basic.ActiveProcessLimit==0
        assert pointer._obj.JobMemoryLimit==512*1024**2
        assert pointer._obj.Basic.LimitFlags==0x2208
        state['frozen']=True;return 1
    def open_process(pid,**kwargs):
        if open_error and pid==102:raise OSError('controlled handle failure')
        return SimpleNamespace(handle=pid,close=lambda:state['closed'].append(pid))
    def terminate(*args):state['terminated']=True;return 1
    def wait(handle,milliseconds):
        assert state['terminated']
        state['waited'].append(handle);state['remaining'].append(milliseconds)
        return 258 if pending else 0
    monkeypatch.setattr(native,'query_job',query)
    monkeypatch.setattr(native,'set_job',set_limits)
    monkeypatch.setattr(native,'terminate_job',terminate)
    monkeypatch.setattr(native,'wait_handle',wait)
    monkeypatch.setattr(native.WindowsProcess,'open',open_process)
    job=native.WindowsJob.__new__(native.WindowsJob);job.handle=123
    return native,job,state


def test_zero_active_count_cannot_skip_waiting_for_owned_child_handles(monkeypatch):
    native,job,state=fake_kernel(monkeypatch)
    job.terminate_and_wait()
    assert state['waited']==[101,102]
    assert state['closed']==[101,102]
    assert state['frozen']


def test_unsignaled_child_refuses_success_and_releases_anchored_handles(monkeypatch):
    native,job,state=fake_kernel(monkeypatch,pending=True)
    with pytest.raises(RuntimeError,match='退出'):job.terminate_and_wait()
    assert sorted(state['closed'])==[101,102]


def test_partial_member_observation_failure_closes_already_opened_handles(monkeypatch):
    native,job,state=fake_kernel(monkeypatch,open_error=True)
    with pytest.raises(OSError):job.terminate_and_wait()
    assert state['closed']==[101]


def test_all_process_waits_share_one_cleanup_deadline(monkeypatch):
    native,job,state=fake_kernel(monkeypatch)
    values=iter([100,101,102])
    monkeypatch.setattr(native.time,'monotonic',lambda:next(values))
    job.terminate_and_wait(seconds=5)
    assert state['remaining']==[4000,3000]


def test_incomplete_member_snapshot_cannot_claim_confirmed_exit(monkeypatch):
    native,job,state=fake_kernel(monkeypatch,partial=True)
    with pytest.raises(RuntimeError,match='成员'):job.terminate_and_wait()


def test_native_cleanup_blocks_new_descendants_before_taking_the_member_snapshot(tmp_path,monkeypatch):
    from app.services.export_tasks import runtime_windows as native
    worker=tmp_path/'probe.py'
    worker.write_text('''import sys,subprocess,time
from pathlib import Path
root=Path(sys.argv[1])
if sys.stdin.buffer.read(1)!=b'G':raise SystemExit(125)
command=[sys.executable,'-I','-S','-c','import time;time.sleep(30)']
child=subprocess.Popen(command,creationflags=0x08000000)
(root/'ready').write_text(str(child.pid))
while not (root/'try-spawn').exists():time.sleep(.005)
try:
    extra=subprocess.Popen(command,creationflags=0x08000000)
except OSError:
    blocked=True
else:
    try:blocked=extra.wait(timeout=.5)!=0
    except subprocess.TimeoutExpired:blocked=False
(root/'result').write_text('blocked' if blocked else 'running')
time.sleep(30)
''',encoding='utf-8')
    job=native.WindowsJob(256*1024**2,max_processes=4)
    process=child=None
    try:
        process=subprocess.Popen([sys._base_executable,'-I','-S',str(worker),str(tmp_path)],
            stdin=subprocess.PIPE,creationflags=subprocess.CREATE_NO_WINDOW)
        handle=native.WindowsProcess.open(process.pid)
        try:job.attach(handle)
        finally:handle.close()
        process.stdin.write(b'G');process.stdin.close()
        deadline=time.monotonic()+5
        while not (tmp_path/'ready').exists() and time.monotonic()<deadline:time.sleep(.01)
        child=native.WindowsProcess.open(int((tmp_path/'ready').read_text()),can_terminate=False)
        assert child is not None and child.alive()
        real_set=native.set_job
        def observe_freeze(handle,kind,pointer,size):
            result=real_set(handle,kind,pointer,size)
            if pointer._obj.Basic.ActiveProcessLimit==0:
                # 冻结只该挡住新成员，不该顺手清掉已在册的进程——这条必须在冻结
                # 生效的当下判定。放到"等探针写出 result"之后再判会把探针那 2 秒里
                # 任何无关退出（CI 上偶发的内存/调度抖动）都算成冻结越界。
                assert child.alive(),'lowering admission must not erase the processes already in the job'
                (tmp_path/'try-spawn').touch()
                deadline=time.monotonic()+2
                while not (tmp_path/'result').exists() and time.monotonic()<deadline:time.sleep(.005)
                assert (tmp_path/'result').read_text()=='blocked'
            return result
        monkeypatch.setattr(native,'set_job',observe_freeze)
        assert child.alive(),'前提：冻结前子进程仍在运行'
        job.terminate_and_wait()
        assert not child.alive()
        process.wait(timeout=2)
    finally:
        job.close()
        if child is not None:child.close()
        if process is not None:
            if process.poll() is None:process.kill()
            process.wait(timeout=3)
            if process.stdin is not None:process.stdin.close()
