"""Linux address-space/parent protection and pidfd-anchored recovery.

PR_SET_PDEATHSIG belongs to the creating thread: spawn on the event-loop thread.
"""
import ctypes
import os
from pathlib import Path
import resource
import select
import signal
from uuid import UUID

def validate_identity(identity):
    try:
        boot, ticks = identity.split(':', 1)
        if str(UUID(boot)) != boot or not ticks.isdigit():
            raise ValueError
    except (ValueError, AttributeError):
        raise RuntimeError('Linux process identity lacks a valid boot generation') from None

def process_identity(pid):
    try:
        fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
        ticks = fields[19]
    except FileNotFoundError:
        return None
    try:
        boot = str(UUID(Path('/proc/sys/kernel/random/boot_id').read_text().strip()))
    except (OSError, ValueError) as error:
        raise RuntimeError('Linux boot generation unavailable') from error
    identity = boot + ':' + ticks
    validate_identity(identity)
    return identity

def check_support():
    if not hasattr(os, 'pidfd_open') or not hasattr(signal, 'pidfd_send_signal'):
        raise RuntimeError('导出运行器需要 pidfd 支持')

class LinuxProcess:
    def __init__(self, fd, identity):
        self.fd, self.identity = fd, identity

    @classmethod
    def open(cls, pid, *, expected_identity=None):
        if expected_identity is not None:
            validate_identity(expected_identity)
        check_support()
        try:
            fd = os.pidfd_open(pid, 0)
        except ProcessLookupError:
            return None
        try:
            identity = process_identity(pid)
            if identity is None or (expected_identity is not None and identity != expected_identity):
                os.close(fd)
                return None
            return cls(fd, identity)
        except BaseException:
            os.close(fd)
            raise

    def alive(self):
        return not bool(select.select([self.fd], [], [], 0)[0])

    def terminate_and_wait(self, seconds=3):
        if self.alive():
            try:
                signal.pidfd_send_signal(self.fd, signal.SIGKILL, None, 0)
            except ProcessLookupError:
                pass
        if not select.select([self.fd], [], [], seconds)[0]:
            raise RuntimeError('无法确认导出进程退出')

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

def guard_child(parent_pid, expected_identity, memory_bytes):
    library = ctypes.CDLL(None, use_errno=True)
    prctl = library.prctl
    prctl.argtypes = [ctypes.c_int] + [ctypes.c_ulong] * 4
    prctl.restype = ctypes.c_int
    if prctl(1, signal.SIGKILL, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), 'PR_SET_PDEATHSIG failed')
    if os.getppid() != parent_pid or process_identity(parent_pid) != expected_identity:
        raise RuntimeError('导出父进程身份已变更')
    resource.setrlimit(resource.RLIMIT_AS, (memory_bytes, memory_bytes))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
