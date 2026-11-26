"""DEP-07: exercise real Settings from an isolated copy, never the live .env/data."""
import importlib.util
import shutil
import sys
import sysconfig
import json
import os
import subprocess
from pathlib import Path
import pytest


@pytest.fixture(autouse=True)
def _utf8_child_stdio(monkeypatch):
    # Child Python emits Chinese migration paths; match subprocess' UTF-8 decoder.
    # Setting only the parent decoder leaves Windows children emitting cp936.
    monkeypatch.setenv('PYTHONIOENCODING', 'utf-8')

FIELDS = ('SQLITE_PATH', 'UPLOAD_DIR', 'BACKUP_DIR', 'LOG_DIR', 'TEMPLATE_DIR', 'EXPORT_TASK_DIR')


def copy_sqlite_runtime(source, backend):
    """A standalone application copy needs its runtime module and verified DLL."""
    for name in ('sqlite_runtime.py','sitecustomize.py'):
        shutil.copyfile(source/name,backend/name)
    if os.name == 'nt':
        target = backend/'vendor/sqlite/win-x64'
        target.mkdir(parents=True)
        shutil.copyfile(source/'vendor/sqlite/win-x64/sqlite3.dll',target/'sqlite3.dll')


@pytest.fixture
def copied_config(tmp_path, monkeypatch):
    backend = tmp_path / 'project' / 'backend'
    app = backend / 'app'
    app.mkdir(parents=True)
    shutil.copyfile(Path(__file__).parents[1] / 'app/config.py', app / 'config.py')
    (backend / '.env').write_text('APP_NAME=AnchoredApplication\n', encoding='utf-8')
    for field in (*FIELDS, 'APP_NAME'):
        monkeypatch.delenv(field, raising=False)
    def load():
        spec = importlib.util.spec_from_file_location('isolated_dep07_config', app / 'config.py')
        module = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, spec.name, module)
        spec.loader.exec_module(module)
        return module
    return backend, load


def paths(settings):
    return (settings.database_url, str(settings.upload_dir_path), str(settings.backup_dir_path),
        str(settings.log_dir_path), str(settings.template_dir_path), str(settings.export_task_dir_path))


def test_all_relative_storage_paths_use_application_root_across_workdirs(copied_config, tmp_path, monkeypatch):
    backend, load = copied_config
    workdirs = [backend.parent, backend, tmp_path / 'elsewhere']
    workdirs[-1].mkdir()
    actual = []
    for cwd in workdirs:
        monkeypatch.chdir(cwd)
        settings = load().Settings(_env_file=None, SQLITE_PATH='data/test.db', UPLOAD_DIR='assets',
            BACKUP_DIR='backup-files', LOG_DIR='runtime-logs', TEMPLATE_DIR='templates', EXPORT_TASK_DIR='tasks')
        actual.append(paths(settings))
    expected = ('sqlite+aiosqlite:///' + str((backend/'data/test.db').resolve()),
        *[str((backend/p).resolve()) for p in ('assets','backup-files','runtime-logs','templates','tasks')])
    assert actual == [expected] * 3


def test_default_env_is_loaded_from_application_root_not_start_directory(copied_config, tmp_path, monkeypatch):
    backend, load = copied_config
    foreign = tmp_path/'foreign'
    foreign.mkdir()
    (foreign/'.env').write_text('APP_NAME=WrongDirectory\n',encoding='utf-8')
    monkeypatch.chdir(foreign)
    assert load().settings.APP_NAME == 'AnchoredApplication'


def test_direct_path_fields_and_properties_agree_after_chdir(copied_config, tmp_path, monkeypatch):
    backend, load = copied_config
    monkeypatch.chdir(backend)
    settings = load().Settings(_env_file=None)
    elsewhere = tmp_path/'other'
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    assert all(Path(getattr(settings, field)).is_absolute() for field in FIELDS)
    assert str(settings.upload_dir_path) == settings.UPLOAD_DIR
    assert str(settings.backup_dir_path) == settings.BACKUP_DIR
    assert str(settings.export_task_dir_path) == settings.EXPORT_TASK_DIR


@pytest.mark.parametrize('field', FIELDS)
def test_absolute_overrides_remain_absolute_and_unchanged(copied_config, tmp_path, monkeypatch, field):
    backend, load = copied_config
    value = str(tmp_path/'absolute storage'/field)
    monkeypatch.chdir(backend.parent)
    settings = load().Settings(_env_file=None, **{field: value})
    assert getattr(settings, field) == value


@pytest.mark.parametrize('field', FIELDS)
@pytest.mark.parametrize('value', ['', '   '])
def test_empty_storage_paths_are_rejected_before_any_directory_creation(copied_config, field, value):
    from pydantic import ValidationError
    backend, load = copied_config
    before = sorted(p.relative_to(backend).as_posix() for p in backend.rglob('*'))
    with pytest.raises(ValidationError):
        load().Settings(_env_file=None, **{field: value})
    assert sorted(p.relative_to(backend).as_posix() for p in backend.rglob('*')) == before


def test_relative_env_override_uses_application_root_and_os_env_wins(copied_config, tmp_path, monkeypatch):
    backend, load = copied_config
    (backend/'alternate.env').write_text('APP_NAME=Alternate\nUPLOAD_DIR=custom-assets\n',encoding='utf-8')
    monkeypatch.chdir(tmp_path)
    settings = load().Settings(_env_file='alternate.env')
    assert settings.APP_NAME == 'Alternate'
    assert Path(settings.UPLOAD_DIR) == backend/'custom-assets'
    monkeypatch.setenv('APP_NAME', 'EnvironmentWins')
    assert load().Settings(_env_file='alternate.env').APP_NAME == 'EnvironmentWins'


def test_disable_dotenv_does_not_load_local_or_application_env(copied_config, monkeypatch):
    backend, load = copied_config
    monkeypatch.chdir(backend)
    assert load().Settings(_env_file=None).APP_NAME == 'QuestionBank'


def test_alembic_absolute_config_works_from_foreign_workdir(tmp_path):
    import sqlite3
    backend = Path(__file__).resolve().parents[1]
    foreign = tmp_path/'foreign'
    foreign.mkdir()
    database = tmp_path/'迁移 data% paths'/'same.db'
    env = dict(os.environ, SQLITE_PATH=str(database), DB_TYPE='sqlite', APP_ENV='test',
        LOG_DIR=str(tmp_path/'logs'), UPLOAD_DIR=str(tmp_path/'uploads'),
        BACKUP_DIR=str(tmp_path/'backups'), EXPORT_TASK_DIR=str(tmp_path/'tasks'),
        PYTHONDONTWRITEBYTECODE='1')
    for cwd in (foreign, backend.parent, backend):
        result = subprocess.run([sys.executable,'-m','alembic','-c',str(backend/'alembic.ini'),'upgrade','head'],
            cwd=cwd, env=env, capture_output=True, text=True, encoding='utf-8', timeout=30,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        assert result.returncode == 0, result.stderr[-2000:]
    with sqlite3.connect(database) as db:
        assert db.execute('SELECT version_num FROM alembic_version').fetchone() == ('f1a3c5e7b9d2',)
        assert db.execute('PRAGMA integrity_check').fetchall() == [('ok',)]
    assert not (foreign/'data').exists()


@pytest.mark.asyncio
async def test_lifespan_reports_paths_without_credentials_before_database_init(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from loguru import logger
    import app.main as main
    from app.config import Settings
    secret = 'PathDiagnosticSecret_1234567890_long_enough'
    config = Settings(_env_file=None, APP_ENV='test', SQLITE_PATH=str(tmp_path/'new.db'),
        UPLOAD_DIR=str(tmp_path/'uploads'), BACKUP_DIR=str(tmp_path/'backups'),
        LOG_DIR=str(tmp_path/'logs'), TEMPLATE_DIR=str(tmp_path/'templates'), EXPORT_TASK_DIR=str(tmp_path/'tasks'),
        AI_API_KEY=secret, MYSQL_PASSWORD=secret, VISION_AI_API_KEY=secret,
        INITIAL_ADMIN_PASSWORD=secret, SECRET_KEY=secret)
    async def stop():
        raise RuntimeError('stop_before_database_init')
    monkeypatch.setattr(main,'settings',config)
    monkeypatch.setattr(main,'setup_logging',lambda:None)
    monkeypatch.setattr(main,'init_db',stop)
    messages = []
    sink = logger.add(lambda msg:messages.append(str(msg)),format='{message}')
    try:
        with pytest.raises(RuntimeError,match='stop_before_database_init'):
            async with main.lifespan(FastAPI()):
                pytest.fail('lifespan unexpectedly entered')
    finally:
        logger.remove(sink)
    report = next((message for message in messages if message.startswith('Runtime paths: ')), None)
    assert report is not None, messages
    assert secret not in report
    data = json.loads(report.split('Runtime paths: ',1)[1])
    assert data['database'] == {'type':'sqlite','path':str(tmp_path/'new.db'),'state':'missing'}
    assert data['upload_dir'] == str(tmp_path/'uploads')
    assert data['env_files'] == []
    assert not (tmp_path/'new.db').exists()


@pytest.mark.asyncio
@pytest.mark.parametrize('kind',['directory','invalid_file'])
async def test_lifespan_rejects_wrong_database_target_before_init(tmp_path, monkeypatch, kind):
    from fastapi import FastAPI
    import app.main as main
    from app.config import Settings
    path = tmp_path/'wrong.db'
    if kind == 'directory':
        path.mkdir()
    else:
        path.write_bytes(b'not a sqlite database')
    config = Settings(_env_file=None, SQLITE_PATH=str(path))
    called = False
    async def forbidden_init():
        nonlocal called
        called = True
        raise RuntimeError('should not initialize')
    monkeypatch.setattr(main,'settings',config)
    monkeypatch.setattr(main,'setup_logging',lambda:None)
    monkeypatch.setattr(main,'init_db',forbidden_init)
    with pytest.raises(RuntimeError,match='SQLite'):
        async with main.lifespan(FastAPI()):
            pytest.fail('invalid target entered lifespan')
    assert not called
    if kind == 'invalid_file':
        assert path.read_bytes() == b'not a sqlite database'


@pytest.mark.parametrize('state',['missing','empty','existing'])
def test_database_inspection_is_read_only_and_does_not_create_directories(tmp_path, state):
    import sqlite3
    from app.config import Settings
    from app.services.runtime_paths import runtime_path_report
    path = tmp_path/'data'/'target.db'
    if state != 'missing':
        path.parent.mkdir()
        if state == 'empty':
            path.write_bytes(b'')
        else:
            with sqlite3.connect(path) as db:
                db.execute('CREATE TABLE preserved(id INTEGER PRIMARY KEY)')
                db.execute('INSERT INTO preserved VALUES(7)')
    before = path.read_bytes() if path.exists() else None
    config = Settings(_env_file=None, SQLITE_PATH=str(path), UPLOAD_DIR=str(tmp_path/'uploads'),
        BACKUP_DIR=str(tmp_path/'backups'), LOG_DIR=str(tmp_path/'logs'), EXPORT_TASK_DIR=str(tmp_path/'tasks'))
    report = runtime_path_report(config)
    assert report['database']['state'] == state
    assert (path.read_bytes() if path.exists() else None) == before
    assert not (tmp_path/'uploads').exists()
    assert not (tmp_path/'tasks').exists()
    if state == 'missing':
        assert not path.parent.exists()


def test_mysql_report_never_exposes_connection_credentials_or_inspects_sqlite(tmp_path):
    from app.config import Settings
    from app.services.runtime_paths import runtime_path_report
    secret = 'diagnostic-mysql-password'
    wrong = tmp_path/'not-sqlite'
    wrong.write_bytes(b'not SQLite')
    config = Settings(_env_file=None, DB_TYPE='mysql', MYSQL_PASSWORD=secret, SQLITE_PATH=str(wrong),
        UPLOAD_DIR=str(tmp_path/secret/'uploads'), BACKUP_DIR=str(tmp_path/'backups'), EXPORT_TASK_DIR=str(tmp_path/'tasks'))
    report = runtime_path_report(config)
    assert report['database'] == {'type':'mysql'}
    assert secret not in json.dumps(report)
    assert '<REDACTED>' in report['upload_dir']
    assert wrong.read_bytes() == b'not SQLite'


def test_env_override_list_is_anchored_in_order(copied_config, tmp_path, monkeypatch):
    backend, load = copied_config
    (backend/'first.env').write_text('APP_NAME=First\n',encoding='utf-8')
    (backend/'second.env').write_text('APP_NAME=Second\n',encoding='utf-8')
    monkeypatch.chdir(tmp_path)
    settings = load().Settings(_env_file=('first.env','second.env'))
    assert settings.APP_NAME == 'Second'
    assert settings.env_file_paths == (backend/'first.env', backend/'second.env')


@pytest.mark.skipif(os.name != 'nt', reason='Windows ambiguous drive/root-relative syntax')
@pytest.mark.parametrize('path',['C:relative', '\\root-relative'])
def test_windows_ambiguous_paths_are_rejected(copied_config, path):
    from pydantic import ValidationError
    backend, load = copied_config
    with pytest.raises(ValidationError):
        load().Settings(_env_file=None, UPLOAD_DIR=path)


@pytest.mark.parametrize('project_name',['copied project','copied%project'])
def test_actual_application_startup_from_three_workdirs_keeps_same_database_and_assets(tmp_path, project_name):
    import sqlite3
    source = Path(__file__).resolve().parents[1]
    backend = tmp_path/project_name/'backend'
    backend.mkdir(parents=True)
    shutil.copytree(source/'app',backend/'app',ignore=shutil.ignore_patterns('__pycache__'))
    shutil.copytree(source/'alembic',backend/'alembic',ignore=shutil.ignore_patterns('__pycache__'))
    shutil.copyfile(source/'alembic.ini',backend/'alembic.ini')
    copy_sqlite_runtime(source,backend)
    (backend/'.env').write_text('\n'.join([
        'APP_NAME=CopiedApplication', 'SQLITE_PATH=data/source.db', 'UPLOAD_DIR=assets',
        'BACKUP_DIR=backup-files', 'LOG_DIR=runtime-logs', 'TEMPLATE_DIR=templates',
        'EXPORT_TASK_DIR=private-tasks', 'SECRET_KEY=TestStartupSecret_1234567890_unique_chars_only',
        'INITIAL_ADMIN_PASSWORD=TestInitialAdmin_1234567890', 'AI_API_KEY=', 'VISION_AI_API_KEY=',
    ]),encoding='utf-8')
    foreign = tmp_path/'foreign workdir'
    foreign.mkdir()
    (foreign/'.env').write_text('APP_NAME=WrongApplication\nSQLITE_PATH=data/wrong.db\n',encoding='utf-8')
    env = dict(os.environ)
    for key in (*FIELDS,'APP_NAME','SECRET_KEY','INITIAL_ADMIN_PASSWORD','INITIAL_ADMIN_USERNAME'):
        env.pop(key,None)
    env.update(APP_ENV='test',DB_TYPE='sqlite',APP_WORKER_COUNT='1',AI_API_KEY='',VISION_AI_API_KEY='',
        PYTHONPATH=os.pathsep.join([str(backend),sysconfig.get_paths()['purelib']]),
        PYTHONUTF8='1',PYTHONDONTWRITEBYTECODE='1')
    worker = Path(__file__).with_name('application_paths_worker.py')
    results = []
    database = backend/'data/source.db'
    marker = backend/'assets/preserved.txt'
    for index,cwd in enumerate((backend.parent,backend,foreign)):
        process = subprocess.run([sys.executable,str(worker)],cwd=cwd,env=env,
            capture_output=True,text=True,encoding='utf-8',timeout=45,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        assert process.returncode == 0, process.stderr[-3000:]
        line = next(line for line in process.stdout.splitlines() if line.startswith('DEP07_RESULT '))
        result = json.loads(line.removeprefix('DEP07_RESULT '))
        results.append(result)
        assert result['health']['code'] == 0
        assert result['name'] == 'CopiedApplication'
        assert result['users'] == 1
        assert result['subjects'] == (0 if index == 0 else 1)
        assert result['database'] == str(database)
        assert result['env_files'] == [str(backend/'.env')]
        if index == 0:
            with sqlite3.connect(database) as db:
                db.execute("INSERT INTO subjects(id,name,sort,created_at) VALUES(1,'Retained subject',0,'2026-01-01')")
            marker.write_text('preserved asset',encoding='utf-8')
        else:
            assert marker.read_text(encoding='utf-8') == 'preserved asset'
    assert [{k:v for k,v in item.items() if k != 'subjects'} for item in results] == [
        {k:v for k,v in results[0].items() if k != 'subjects'}] * 3
    assert not (foreign/'data').exists()
    assert not (backend.parent/'data').exists()


def test_path_normalization_does_not_hide_reparse_point_before_parent_traversal(tmp_path, monkeypatch):
    from app.config import Settings
    from app.exceptions import BadRequestError
    from app.services import document_image_budget as budget
    link = tmp_path/'linked'
    target = tmp_path/'outside'/'target'
    target.mkdir(parents=True)
    if os.name == 'nt':
        env = dict(os.environ, DEP07_TEST_LINK=str(link), DEP07_TEST_TARGET=str(target))
        result = subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-Command',
            'New-Item -ItemType Junction -Path $env:DEP07_TEST_LINK -Value $env:DEP07_TEST_TARGET | Out-Null'],
            env=env,capture_output=True,text=True,timeout=15,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        if result.returncode:
            pytest.skip('temporary junction unavailable')
    else:
        try:
            link.symlink_to(target,target_is_directory=True)
        except OSError:
            pytest.skip('temporary symlink unavailable')
    try:
        config = Settings(_env_file=None, UPLOAD_DIR=str(link/'..'/'guarded'))
        monkeypatch.setattr(budget,'settings',config)
        with pytest.raises(BadRequestError,match='重解析|符号链接'):
            with budget.document_image_budget('a'*32,0,new_session=True):
                pytest.fail('unsafe configured traversal was accepted')
        assert not (tmp_path/'guarded').exists()
        assert not (tmp_path/'outside'/'guarded').exists()
    finally:
        # Remove only the link itself; never recurse through its target.
        if link.is_symlink():
            link.unlink()
        elif os.name == 'nt' and os.path.isjunction(link):
            link.rmdir()


def test_independent_alembic_cli_imports_app_without_backend_pythonpath(tmp_path):
    import sqlite3
    source = Path(__file__).resolve().parents[1]
    backend = tmp_path/'installed with spaces'/'backend'
    backend.mkdir(parents=True)
    shutil.copytree(source/'app',backend/'app',ignore=shutil.ignore_patterns('__pycache__'))
    shutil.copytree(source/'alembic',backend/'alembic',ignore=shutil.ignore_patterns('__pycache__'))
    shutil.copyfile(source/'alembic.ini',backend/'alembic.ini')
    copy_sqlite_runtime(source,backend)
    foreign = tmp_path/'foreign'
    foreign.mkdir()
    database = tmp_path/'independent.db'
    env = dict(os.environ, PYTHONPATH=sysconfig.get_paths()['purelib'],
        SQLITE_PATH=str(database), LOG_DIR=str(tmp_path/'logs'), APP_ENV='test', DB_TYPE='sqlite',
        PYTHONDONTWRITEBYTECODE='1')
    result = subprocess.run([sys.executable,'-m','alembic','-c',str(backend/'alembic.ini'),'upgrade','head'],
        cwd=foreign,env=env,capture_output=True,text=True,encoding='utf-8',timeout=30,
        creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    assert result.returncode == 0, result.stderr[-2000:]
    with sqlite3.connect(database) as db:
        assert db.execute('SELECT version_num FROM alembic_version').fetchone() == ('f1a3c5e7b9d2',)


def test_migration_entry_handles_percent_space_root_without_backend_pythonpath(tmp_path):
    import sqlite3
    source = Path(__file__).resolve().parents[1]
    backend = tmp_path/'installed% with spaces'/'backend'
    backend.mkdir(parents=True)
    shutil.copytree(source/'app',backend/'app',ignore=shutil.ignore_patterns('__pycache__'))
    shutil.copytree(source/'alembic',backend/'alembic',ignore=shutil.ignore_patterns('__pycache__'))
    shutil.copyfile(source/'alembic.ini',backend/'alembic.ini')
    copy_sqlite_runtime(source,backend)
    (backend/'tools').mkdir()
    shutil.copyfile(source/'tools/migrate.py',backend/'tools/migrate.py')
    foreign = tmp_path/'foreign'
    foreign.mkdir()
    database = tmp_path/'private data%'/'entry.db'
    env = dict(os.environ, PYTHONPATH=sysconfig.get_paths()['purelib'],
        SQLITE_PATH=str(database), LOG_DIR=str(tmp_path/'logs'), APP_ENV='test', DB_TYPE='sqlite',
        PYTHONDONTWRITEBYTECODE='1')
    for command in (['upgrade','head'],['current']):
        result = subprocess.run([sys.executable,str(backend/'tools/migrate.py'),*command],
            cwd=foreign,env=env,capture_output=True,text=True,encoding='utf-8',timeout=30,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        assert result.returncode == 0, result.stderr[-2000:]
        if command == ['current']:
            assert 'f1a3c5e7b9d2' in result.stdout
    with sqlite3.connect(database) as db:
        assert db.execute('SELECT version_num FROM alembic_version').fetchone() == ('f1a3c5e7b9d2',)
    result = subprocess.run([sys.executable,str(backend/'tools/migrate.py'),'-c','other.ini','upgrade','head'],
        cwd=foreign,env=env,capture_output=True,text=True,encoding='utf-8',timeout=15,
        creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    assert result.returncode == 2
    assert not (foreign/'data').exists()
