"""Standard-library-only GO worker; Office starts after its parent attaches the Job."""
import os
from pathlib import Path
import subprocess
import sys
import threading


def main():
    timer = threading.Timer(5, lambda: os._exit(124))
    timer.daemon = True
    timer.start()
    if sys.stdin.buffer.read(1) != b'G':
        return 125
    timer.cancel()
    work, engine = map(Path,sys.argv[1:])
    result = subprocess.run([
        str(engine), '-env:UserInstallation='+(work/'profile').as_uri(),
        '--headless','--nologo','--nodefault','--norestore',
        '--convert-to','docx:Office Open XML Text','--outdir',str(work/'output'),str(work/'source.doc'),
    ],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
       creationflags=subprocess.CREATE_NO_WINDOW,check=False)
    return result.returncode


if __name__ == '__main__':
    raise SystemExit(main())
