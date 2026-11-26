"""Use the selected environment without the Windows venv PID/path redirector."""
import os
from pathlib import Path
import sys
import sysconfig


def python_process():
    environment = {key: value for key, value in os.environ.items() if not key.startswith('COV_CORE_')}
    environment['PYTHONPATH'] = os.pathsep.join([
        str(Path(__file__).resolve().parents[1]), sysconfig.get_paths()['purelib']])
    environment.update(PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1')
    return (sys._base_executable if sys.platform == 'win32' else sys.executable), environment
