"""就绪/恢复门禁必须覆盖当前 ORM 的每张表每一列。

F05：`REQUIRED_TABLE_COLUMNS` 是手写清单，漏登记的表/列会让缺表缺列的库照样报 ready。
这里把「清单必须覆盖 metadata」钉成测试，并对新增的每张表、每个关键列做故障注入。
"""
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config

import app.models  # noqa: F401 - 注册全部 ORM 表
from app.config import settings
from app.database import Base
from app.exceptions import MigrationAuditRequiredError
from app.services.schema_readiness import require_database_schema
from app.services.sqlite_restore import REQUIRED_TABLE_COLUMNS, resolve_alembic_head

BACKEND = Path(__file__).resolve().parents[1]


def test_required_columns_cover_every_orm_table_and_column():
    """新增模型/迁移后忘了登记清单，必须在这里红，而不是等到缺表库报 ready。"""
    missing_tables = sorted(set(Base.metadata.tables) - set(REQUIRED_TABLE_COLUMNS))
    assert missing_tables == [], f'清单未登记这些表: {missing_tables}'
    for name, table in Base.metadata.tables.items():
        missing = sorted({column.name for column in table.columns} - set(REQUIRED_TABLE_COLUMNS[name]))
        assert missing == [], f'{name} 未登记这些列: {missing}'


def _migrated_database(tmp_path, monkeypatch) -> Path:
    path = tmp_path / 'migrated.db'
    monkeypatch.setattr(settings, 'DB_TYPE', 'sqlite')
    monkeypatch.setattr(settings, 'SQLITE_PATH', str(path))
    config = Config(str(BACKEND / 'alembic.ini'))
    config.set_main_option('script_location', str(BACKEND / 'alembic'))
    command.upgrade(config, 'head')
    return path


def _check(path: Path):
    engine = sa.create_engine('sqlite:///' + str(path))
    try:
        with engine.connect() as connection:
            require_database_schema(connection, resolve_alembic_head(
                BACKEND / 'alembic.ini', settings.database_url))
    finally:
        engine.dispose()


def test_complete_database_passes_the_check(tmp_path, monkeypatch):
    path = _migrated_database(tmp_path, monkeypatch)
    _check(path)  # 不抛异常


@pytest.mark.parametrize('table', [
    'favorite_folders',
    'favorite_items',
    'favorite_folder_shares',
    'question_difficulty_assessments',
    'tag_merge_logs',
])
def test_each_business_table_is_required(table, tmp_path, monkeypatch):
    path = _migrated_database(tmp_path, monkeypatch)
    with sa.create_engine('sqlite:///' + str(path)).connect() as connection:
        connection.exec_driver_sql(f'DROP TABLE "{table}"')
        connection.commit()
    with pytest.raises(MigrationAuditRequiredError):
        _check(path)


def test_tag_merge_source_question_ids_is_required(tmp_path, monkeypatch):
    """c9d1e3f5a7b2 新增的列也要进清单：没有它 undo 恢复不了交集题。"""
    path = _migrated_database(tmp_path, monkeypatch)
    with sa.create_engine('sqlite:///' + str(path)).connect() as connection:
        connection.exec_driver_sql(
            'ALTER TABLE tag_merge_logs RENAME COLUMN source_question_ids TO legacy_missing')
        connection.commit()
    with pytest.raises(MigrationAuditRequiredError):
        _check(path)
