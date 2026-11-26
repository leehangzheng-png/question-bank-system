"""Win32 handles anchor identities; the non-inherited Job owns worker lifetime.

See Microsoft Learn: winnt JOBOBJECT_EXTENDED_LIMIT_INFORMATION and Job Objects.
"""
import ctypes
from ctypes import wintypes as w
import os
import threading
import time

kernel = ctypes.WinDLL('kernel32', use_last_error=True)
SIZE_T = ctypes.c_size_t

class BasicLimits(ctypes.Structure):
    _fields_ = [('ProcessTime', ctypes.c_longlong), ('JobTime', ctypes.c_longlong),
                ('LimitFlags', w.DWORD), ('MinimumWorkingSet', SIZE_T), ('MaximumWorkingSet', SIZE_T),
                ('ActiveProcessLimit', w.DWORD), ('Affinity', SIZE_T), ('PriorityClass', w.DWORD),
                ('SchedulingClass', w.DWORD)]

class IoCounters(ctypes.Structure):
    _fields_ = [(name, ctypes.c_ulonglong) for name in (
        'ReadOperations', 'WriteOperations', 'OtherOperations', 'ReadBytes', 'WriteBytes', 'OtherBytes')]

class ExtendedLimits(ctypes.Structure):
    _fields_ = [('Basic', BasicLimits), ('Io', IoCounters), ('ProcessMemoryLimit', SIZE_T),
                ('JobMemoryLimit', SIZE_T), ('PeakProcessMemoryUsed', SIZE_T), ('PeakJobMemoryUsed', SIZE_T)]

def declare(name, args, result):
    function = getattr(kernel, name)
    function.argtypes, function.restype = args, result
    return function

open_process = declare('OpenProcess', [w.DWORD, w.BOOL, w.DWORD], w.HANDLE)
close_handle = declare('CloseHandle', [w.HANDLE], w.BOOL)
get_times = declare('GetProcessTimes', [w.HANDLE] + [ctypes.POINTER(w.FILETIME)] * 4, w.BOOL)
wait_handle = declare('WaitForSingleObject', [w.HANDLE, w.DWORD], w.DWORD)
terminate_process = declare('TerminateProcess', [w.HANDLE, w.UINT], w.BOOL)
create_job = declare('CreateJobObjectW', [ctypes.c_void_p, w.LPCWSTR], w.HANDLE)
set_job = declare('SetInformationJobObject', [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD], w.BOOL)
assign_job = declare('AssignProcessToJobObject', [w.HANDLE, w.HANDLE], w.BOOL)
terminate_job = declare('TerminateJobObject', [w.HANDLE, w.UINT], w.BOOL)
query_job = declare('QueryInformationJobObject', [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD)], w.BOOL)
set_handle_info = declare('SetHandleInformation', [w.HANDLE, w.DWORD, w.DWORD], w.BOOL)
get_handle_info = declare('GetHandleInformation', [w.HANDLE, ctypes.POINTER(w.DWORD)], w.BOOL)

def checked(value):
    if not value:
        raise ctypes.WinError(ctypes.get_last_error())
    return value

class WindowsProcess:
    def __init__(self, handle):
        self.handle = handle

    @classmethod
    def open(cls, pid, *, can_terminate=True):
        access = 0x00100000 | 0x1000
        if can_terminate:
            access |= 0x0100 | 0x0001
        handle = open_process(access, False, pid)
        if not handle:
            if ctypes.get_last_error() == 87:
                return None
            checked(handle)
        return cls(handle)

    @property
    def identity(self):
        created, exited, kernel_time, user_time = (w.FILETIME() for _ in range(4))
        checked(get_times(self.handle, ctypes.byref(created), ctypes.byref(exited),
                          ctypes.byref(kernel_time), ctypes.byref(user_time)))
        return str((created.dwHighDateTime << 32) | created.dwLowDateTime)

    def alive(self):
        result = wait_handle(self.handle, 0)
        if result not in (0, 258):
            raise ctypes.WinError(ctypes.get_last_error())
        return result == 258

    def terminate_and_wait(self, seconds=3):
        if self.alive():
            checked(terminate_process(self.handle, 122))
        result = wait_handle(self.handle, int(seconds * 1000))
        if result != 0:
            raise RuntimeError('无法确认导出进程退出')

    def close(self):
        if self.handle:
            checked(close_handle(self.handle))
            self.handle = None

class WindowsJob:
    def __init__(self, memory_bytes, *, max_processes=1):
        if type(max_processes) is not int or not 1 <= max_processes <= 4:
            raise ValueError('Job process limit must be between one and four')
        self.handle = checked(create_job(None, None))
        self._stopping = False
        try:
            checked(set_handle_info(self.handle, 1, 0))
            limits = ExtendedLimits()
            # No breakaway flags. Export/PDF stay at one; Office owns its launcher tree.
            limits.Basic.LimitFlags = 0x2000 | 0x0200 | 0x0008
            limits.Basic.ActiveProcessLimit = max_processes
            limits.JobMemoryLimit = memory_bytes
            checked(set_job(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)))
            if self.inheritable:
                raise RuntimeError('导出 Job 句柄不能继承')
        except BaseException:
            self.close()
            raise

    @property
    def inheritable(self):
        flags = w.DWORD()
        checked(get_handle_info(self.handle, ctypes.byref(flags)))
        return bool(flags.value & 1)

    def attach(self, process):
        if self._stopping:
            raise RuntimeError('已停止的进程容器不能接收新进程')
        checked(assign_job(self.handle, process.handle))

    def terminate_and_wait(self, seconds=5):
        class ProcessIds(ctypes.Structure):
            _fields_ = [('NumberOfAssignedProcesses', w.DWORD),
                        ('NumberOfProcessIdsInList', w.DWORD), ('ProcessIdList', SIZE_T * 4)]
        class Accounting(ctypes.Structure):
            _fields_ = [(name, ctypes.c_longlong) for name in (
                'UserTime', 'KernelTime', 'PeriodUserTime', 'PeriodKernelTime')] + [
                (name, w.DWORD) for name in ('PageFaults','TotalProcesses','ActiveProcesses','TerminatedProcesses')]
        deadline = time.monotonic() + seconds
        self._stopping = True
        members = []
        try:
            # No new child can join after this point. Preserve memory and all
            # other limits while lowering admission to zero, then anchor the
            # current members before requesting asynchronous termination.
            limits, length = ExtendedLimits(), w.DWORD()
            checked(query_job(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits), ctypes.byref(length)))
            limits.Basic.LimitFlags |= 0x0008
            limits.Basic.ActiveProcessLimit = 0
            checked(set_job(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)))
            pids = ProcessIds()
            checked(query_job(self.handle, 3, ctypes.byref(pids), ctypes.sizeof(pids), ctypes.byref(length)))
            if (pids.NumberOfAssignedProcesses > 4 or pids.NumberOfProcessIdsInList > 4
                    or pids.NumberOfAssignedProcesses != pids.NumberOfProcessIdsInList):
                raise RuntimeError('Office进程成员超过受控上限')
            for pid in pids.ProcessIdList[:pids.NumberOfProcessIdsInList]:
                member = WindowsProcess.open(pid, can_terminate=False)
                if member is not None:
                    members.append(member)
            checked(terminate_job(self.handle, 124))
            for member in members:
                remaining = max(0, int((deadline - time.monotonic()) * 1000))
                result = wait_handle(member.handle, remaining)
                if result == 258:
                    raise RuntimeError('无法确认Office子进程退出')
                if result != 0:
                    raise ctypes.WinError(ctypes.get_last_error())
        finally:
            close_error = None
            for member in members:
                try:
                    member.close()
                except OSError as exc:
                    close_error = exc
            if close_error is not None:
                raise close_error
        # Accounting zero is checked only after per-process exit witnesses.
        # TerminateJobObject/ActiveProcesses alone are not a wait barrier.
        while True:
            accounting, length = Accounting(), w.DWORD()
            checked(query_job(self.handle, 1, ctypes.byref(accounting), ctypes.sizeof(accounting), ctypes.byref(length)))
            if not accounting.ActiveProcesses:
                return
            if time.monotonic() >= deadline:
                raise RuntimeError('无法确认Office进程树退出')
            time.sleep(.01)

    def close(self):
        if self.handle:
            checked(close_handle(self.handle))
            self.handle = None

def process_identity(pid):
    process = WindowsProcess.open(pid, can_terminate=False)
    if process is None:
        return None
    try:
        return process.identity
    finally:
        process.close()

def guard_parent(parent_pid, expected_identity):
    """Cover the pre-Job handshake gap with an anchored parent process handle."""
    parent = WindowsProcess.open(parent_pid, can_terminate=False)
    if parent is None or parent.identity != expected_identity or not parent.alive():
        if parent is not None:
            parent.close()
        raise RuntimeError('导出父进程身份已变更')
    def watch():
        result = wait_handle(parent.handle, 0xFFFFFFFF)
        parent.close()
        os._exit(121 if result == 0 else 123)
    threading.Thread(target=watch, daemon=True).start()
