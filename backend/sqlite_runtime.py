"""Load the project's verified SQLite DLL before Python binds _sqlite3 on Windows.

Other platforms use their supplied SQLite; WAL startup separately checks its version.
No database is opened here. Keep the handle alive for the process lifetime.
"""
import ctypes
import hashlib
from pathlib import Path
import struct
import sys

_library = None
_DLL_SHA256 = 'ab57d0437795ecc757cb693f32ea224173fa9856594d95cfa6b5033e645cd1ec'


def load_sqlite_library():
    global _library
    if sys.platform != 'win32' or _library is not None:
        return
    if '_sqlite3' in sys.modules:
        # Never attempt to replace a live SQLite library; startup checks fail closed.
        return
    if struct.calcsize('P') != 8:
        raise RuntimeError('Project SQLite runtime requires Windows x64')
    path = Path(__file__).resolve().parent / 'vendor/sqlite/win-x64/sqlite3.dll'
    if hashlib.sha256(path.read_bytes()).hexdigest() != _DLL_SHA256:
        raise RuntimeError('Project SQLite library checksum mismatch')
    _library = ctypes.WinDLL(str(path))
