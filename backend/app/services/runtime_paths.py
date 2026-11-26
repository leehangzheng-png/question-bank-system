"""Read-only startup path diagnostics; never search, migrate or relocate a DB."""
from __future__ import annotations
from pydantic import SecretStr
from app.config import APPLICATION_ROOT, Settings, application_path


def runtime_path_report(config: Settings) -> dict:
    database = {'type': config.DB_TYPE}
    if config.DB_TYPE == 'sqlite':
        path = config.sqlite_db_path
        try:
            if not path.exists():
                state = 'missing'
            elif not path.is_file():
                raise RuntimeError('SQLite配置目标必须是文件，拒绝初始化或覆盖')
            elif path.stat().st_size == 0:
                state = 'empty'
            else:
                with path.open('rb') as stream:
                    if stream.read(16) != b'SQLite format 3\x00':
                        raise RuntimeError('SQLite配置目标不是有效数据库文件，拒绝初始化或覆盖')
                state = 'existing'
        except OSError as exc:
            raise RuntimeError('无法只读检查SQLite配置目标，请核对路径及权限') from exc
        database.update(path=str(path), state=state)
    report = {
        'application_root': str(APPLICATION_ROOT),
        'env_files': [str(path) for path in config.env_file_paths],
        'database': database,
        'upload_dir': str(application_path(config.UPLOAD_DIR)),
        'backup_dir': str(application_path(config.BACKUP_DIR)),
        'log_dir': str(application_path(config.LOG_DIR)),
        'template_dir': str(application_path(config.TEMPLATE_DIR)),
        'export_task_dir': str(config.export_task_dir_path),
    }
    # Only allowlisted path/state fields are reported; also redact configured
    # credentials if an operator has accidentally embedded one in a directory.
    secrets = []
    for name in ('SECRET_KEY', 'AI_API_KEY', 'VISION_AI_API_KEY', 'MYSQL_PASSWORD', 'INITIAL_ADMIN_PASSWORD'):
        value = getattr(config, name)
        if isinstance(value, SecretStr):
            value = value.get_secret_value()
        if value:
            secrets.append(value)
    def redact(value):
        if isinstance(value, dict):
            return {key: redact(item) for key, item in value.items()}
        if isinstance(value, list):
            return [redact(item) for item in value]
        if isinstance(value, str):
            for secret in sorted(secrets, key=len, reverse=True):
                value = value.replace(secret, '<REDACTED>')
        return value
    return redact(report)
