"""Read-only startup/readiness checks; schema drift requires an explicit audit."""
import sqlalchemy as sa

from app.exceptions import MigrationAuditRequiredError
from app.services.analysis_schema import require_unique_constraints


REQUIRED_UNIQUE_KEYS = {
    'tags': {('name',): '标签名称唯一索引'},
    'analysis_drafts': {('user_id', 'request_id'): 'AI分析请求唯一索引'},
    'practice_answers': {
        ('session_id', 'question_id'): '练习作答唯一索引: session_id,question_id',
        ('session_id', 'submission_id'): '练习作答唯一索引: session_id,submission_id',
    },
    'imports': {
        ('smart_doc_session_id',): '智能文档会话唯一索引',
        ('smart_text_draft_id',): '智能文本草稿唯一索引',
    },
    'import_batch_items': {
        ('batch_id', 'ordinal'): '批次题目序号唯一索引: batch_id,ordinal',
    },
    'import_batches': {
        ('user_id', 'request_id'): '批次请求唯一索引',
    },
}


def require_sqlite_constraints(execute):
    """Inspect the actual SQLite keys on the connection being restored or served."""
    for table, required in REQUIRED_UNIQUE_KEYS.items():
        unique_keys = set()
        for index in execute(f'PRAGMA main.index_list("{table}")'):
            if index[2] and not index[4]:  # unique, unconditional
                name = index[1].replace('"', '""')
                unique_keys.add(tuple(row[2] for row in execute(f'PRAGMA main.index_info("{name}")')))
        for columns, label in required.items():
            if columns not in unique_keys:
                raise MigrationAuditRequiredError(f'缺少{label}')

    foreign_keys = list(execute('PRAGMA main.foreign_key_list("share_links")'))
    owner_ids = {row[0] for row in foreign_keys if row[3] == 'user_id'}
    owner_rows = [row for row in foreign_keys if row[0] in owner_ids]
    if len(owner_rows) != 1 or (owner_rows[0][2:5] != ('users', 'user_id', 'id')
                                or owner_rows[0][6].upper() != 'SET NULL'):
        raise MigrationAuditRequiredError('分享归属外键必须为 user_id → users.id ON DELETE SET NULL')


def require_database_schema(connection, expected_revision):
    # Imported locally to keep startup imports independent of restore services.
    from app.services.sqlite_restore import REQUIRED_TABLE_COLUMNS

    for table, columns in REQUIRED_TABLE_COLUMNS.items():
        # 用 Core 构造列/表引用，标识符交给 SQLAlchemy 引用规则；不再 f-string 拼 SQL。
        probe = sa.select(*(sa.column(column) for column in sorted(columns))
                          ).select_from(sa.table(table)).limit(0)
        try:
            connection.execute(probe)
        except (sa.exc.OperationalError, sa.exc.ProgrammingError) as exc:
            # 缺表/缺列要给出可读的中文结论，而不是把驱动的 no such table 直接抛上去；
            # 健康检查按异常兜底成 503，这条消息会进日志。
            raise MigrationAuditRequiredError(f'数据库缺少表或列：{table}') from exc
    revisions = connection.execute(sa.text('SELECT version_num FROM alembic_version')).scalars().all()
    if revisions != [expected_revision]:
        raise MigrationAuditRequiredError('Database revision is not application head; manual audit required')
    if connection.dialect.name == 'sqlite':
        require_sqlite_constraints(connection.exec_driver_sql)
        return
    require_unique_constraints(connection, [
        (table, list(columns)) for table, keys in REQUIRED_UNIQUE_KEYS.items() for columns in keys
    ])
    inspector = sa.inspect(connection)
    owner_fks = [fk for fk in inspector.get_foreign_keys('share_links')
                 if 'user_id' in fk['constrained_columns']]
    if len(owner_fks) != 1:
        raise MigrationAuditRequiredError('Share owner foreign key requires manual audit')
    fk = owner_fks[0]
    if not (fk['constrained_columns'] == ['user_id'] and fk['referred_table'] == 'users'
            and fk['referred_columns'] == ['id']
            and fk.get('referred_schema') in (None, inspector.default_schema_name)
            and (fk.get('options', {}).get('ondelete') or '').upper() == 'SET NULL'):
        raise MigrationAuditRequiredError('Share owner foreign key target/action requires manual audit')