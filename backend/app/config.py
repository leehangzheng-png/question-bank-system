"""应用配置模块。

从 .env 文件和环境变量读取配置，支持 SQLite / MySQL 切换。
"""

from __future__ import annotations

import secrets
import os
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, PrivateAttr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

APPLICATION_ROOT = Path(__file__).resolve().parents[1]


def application_path(value: str | Path) -> Path:
    """Anchor configuration paths without following/hiding symlinks."""
    if not str(value).strip():
        raise ValueError('运行路径不能为空')
    path = Path(value)
    if path.anchor and not path.is_absolute():
        raise ValueError('运行路径不能是驱动器相对或根相对路径')
    # abspath/resolve would erase linked/.. before consumers can lstat it.
    # APPLICATION_ROOT is already absolute, so joining anchors without collapsing.
    return path if path.is_absolute() else APPLICATION_ROOT / path


class Settings(BaseSettings):
    """全局应用配置。

    所有配置项均可通过环境变量或 .env 文件覆盖。
    """

    model_config = SettingsConfigDict(
        env_file=APPLICATION_ROOT / '.env',
        env_file_encoding="utf-8",
        extra="ignore",
        validate_default=True,
    )
    _env_file_paths: tuple[Path, ...] = PrivateAttr(default=())

    def __init__(self, **values):
        files = values.get('_env_file', self.model_config.get('env_file'))
        if files is None:
            paths = ()
        elif isinstance(files, (str, os.PathLike)):
            paths = (application_path(files),)
        else:
            paths = tuple(application_path(path) for path in files)
        values['_env_file'] = paths or None
        super().__init__(**values)
        self._env_file_paths = paths

    # -------------------- 服务器配置 --------------------
    APP_NAME: str = "QuestionBank"
    APP_VERSION: str = "1.0.0"
    APP_ENV: Literal["development", "test", "production"] = "development"
    HOST: str = "127.0.0.1"
    PORT: int = 8000
    DEBUG: bool = False
    CORS_ORIGINS: list[str] = [
        "http://localhost:3000",
        "http://localhost:5173",
        "http://127.0.0.1:3000",
        "http://127.0.0.1:5173",
    ]

    # -------------------- 数据库配置 --------------------
    DB_TYPE: Literal["sqlite", "mysql"] = "sqlite"

    # SQLite
    SQLITE_PATH: str = "./data/question_bank.db"

    # MySQL
    MYSQL_HOST: str = "localhost"
    MYSQL_PORT: int = 3306
    MYSQL_USER: str = "root"
    MYSQL_PASSWORD: str = ""
    MYSQL_DATABASE: str = "question_bank"

    # -------------------- 文件上传 --------------------
    UPLOAD_DIR: str = "./uploads"
    # 列表缩略图缓存（派生数据，不进备份包；删题时随图片一起清）
    THUMB_DIR: str = "./data/thumbs"
    MAX_UPLOAD_SIZE_MB: int = Field(default=50, ge=1)
    IMAGE_MAX_FRAME_PIXELS: int = Field(default=20_000_000, ge=1)
    IMAGE_MAX_FRAMES: int = Field(default=100, ge=1)
    IMAGE_MAX_TOTAL_PIXELS: int = Field(default=100_000_000, ge=1)
    UPLOAD_FORM_OVERHEAD_KB: int = Field(default=1024, ge=1)
    IMPORT_MAX_UPLOAD_MB: int = Field(default=30, ge=1)
    IMPORT_DEFAULT_SUBJECT_ID: int | None = Field(default=None, gt=0)
    SMART_DOC_MAX_UPLOAD_MB: int = Field(default=30, ge=1)
    OFFICE_CONVERTER_PATH: str = ''
    OFFICE_CONVERT_TIMEOUT_SECONDS: float = Field(default=60, gt=0, le=120)
    OFFICE_CONVERT_MEMORY_MB: int = Field(default=2048, ge=512, le=4096)
    SMART_DOC_MAX_PAGES: int = Field(default=100, ge=1)
    IMPORT_MAX_UNPACKED_MB: int = Field(default=256, ge=1)
    IMPORT_MAX_ARCHIVE_ENTRIES: int = Field(default=5000, ge=1)
    IMPORT_MAX_ARCHIVE_METADATA_MB: int = Field(default=16, ge=1)
    MAX_EXPORT_QUESTIONS: int = Field(default=500, ge=1)
    EXPORT_TASK_DIR: str = "./data/export_tasks"
    EXPORT_TASK_MAX_ACTIVE: int = Field(default=20, ge=1)
    EXPORT_TASK_MAX_ACTIVE_PER_USER: int = Field(default=3, ge=1)
    EXPORT_TASK_QUEUE_TTL_SECONDS: int = Field(default=1800, ge=1)
    EXPORT_TASK_TIMEOUT_SECONDS: int = Field(default=120, ge=1)
    EXPORT_TASK_BATCH_SIZE: int = Field(default=100, ge=1)
    EXPORT_TASK_MEMORY_MB: int = Field(default=1024, ge=1)
    EXPORT_TASK_INPUT_MB: int = Field(default=32, ge=1)
    EXPORT_TASK_IMAGES_MB: int = Field(default=256, ge=1)
    EXPORT_TASK_OUTPUT_MB: int = Field(default=128, ge=1)
    EXPORT_TASK_DISK_MB: int = Field(default=1024, ge=1)
    EXPORT_TASK_RESULT_TTL_SECONDS: int = Field(default=86400, ge=1)
    EXPORT_TASK_RECORD_TTL_SECONDS: int = Field(default=604800, ge=1)
    # Task 7 已批（用户 2026-11-11）：569 份全量实测里图片数最高 420 张，取 512 一次吃下；le 留到 600 是为了下次量测不必再改代码（默认值等于上限的形状不可取）。
    SMART_DOC_MAX_IMAGES: int = Field(default=512, ge=1, le=600)
    SMART_DOC_TEMP_MAX_MB: int = Field(default=1024, ge=1)
    SMART_DOC_TEMP_MAX_SESSIONS: int = Field(default=50, ge=1)
    SMART_DOC_SESSION_MAX_MB: int = Field(default=128, ge=1)
    PDF_PARSE_MEMORY_MB: int = Field(default=3072, ge=128)
    PDF_PARSE_TIMEOUT_SECONDS: float = Field(default=180, gt=0, le=210)
    MATH_OCR_ENABLED: bool = False
    MATH_OCR_MODEL_DIR: str = ''
    SMART_DOC_OCR_MAX_PAGES: int = Field(default=20, ge=1, le=100)
    SMART_DOC_OCR_PAGE_PIXELS: int = Field(default=8_000_000, ge=100_000, le=20_000_000)
    SMART_DOC_OCR_TOTAL_PIXELS: int = Field(default=80_000_000, ge=100_000)
    SMART_DOC_OCR_MAX_REGIONS: int = Field(default=80, ge=1, le=100)
    SMART_DOC_OCR_TIMEOUT_SECONDS: int = Field(default=180, ge=1, le=300)
    SMART_DOC_RECOGNITION_TIMEOUT_SECONDS: float = Field(default=210, gt=0, le=210)

    # -------------------- 模板 --------------------
    TEMPLATE_DIR: str = "./templates"

    # -------------------- 备份 --------------------
    BACKUP_DIR: str = "./backups"
    # 新题保存后是否自动跑一次认知负荷判档（v2.5）。关掉则新题保持请求里的星级。
    DIFFICULTY_AUTO_JUDGE: bool = Field(default=True)

    MAX_BACKUP_COUNT: int = Field(default=10, gt=0)
    SQLITE_RESTORE_MAX_SQL_MB: int = 256
    SQLITE_RESTORE_DRAIN_TIMEOUT_SECONDS: float = 30.0
    APP_WORKER_COUNT: int = 1
    BACKUP_PACKAGE_MAX_ARCHIVE_MB: int = Field(default=2048, gt=0)
    BACKUP_PACKAGE_MAX_UNPACKED_MB: int = Field(default=4096, gt=0)
    BACKUP_PACKAGE_MAX_ASSET_MB: int = Field(default=50, gt=0)
    BACKUP_PACKAGE_MAX_ENTRIES: int = Field(default=10_000, gt=0)
    BACKUP_PACKAGE_MAX_MANIFEST_MB: int = Field(default=16, gt=0)

    # -------------------- 日志 --------------------
    LOG_DIR: str = "./logs"

    # -------------------- AI 智能解析 --------------------
    AI_PROVIDER: str = "openai"    # "openai" (DeepSeek/Qwen/等) 或 "anthropic"
    AI_API_KEY: str = ""           # API Key（留空则使用纯规则解析）
    AI_API_BASE: str = "https://api.deepseek.com"  # API 地址
    AI_MODEL: str = "deepseek-chat"                # 模型名

    # Dedicated OpenAI-compatible embeddings; never infer from chat settings.
    EMBEDDING_API_KEY: SecretStr = SecretStr("")
    EMBEDDING_API_BASE: str = ""
    EMBEDDING_MODEL: str = ""
    EMBEDDING_DIMENSIONS: int = Field(default=1536, ge=1, le=4096)

    @field_validator('EMBEDDING_DIMENSIONS', mode='before')
    @classmethod
    def embedding_dimension_integer(cls, value):
        if isinstance(value, bool):
            raise ValueError('embedding dimensions must be an integer')
        return value

    @field_validator('EMBEDDING_API_BASE')
    @classmethod
    def embedding_endpoint(cls, value):
        from urllib.parse import urlsplit
        value = value.strip().rstrip('/')
        if value:
            url = urlsplit(value)
            if url.scheme not in ('http', 'https') or not url.hostname or url.username or url.password or url.query or url.fragment:
                raise ValueError('embedding endpoint must be a plain HTTP(S) base URL')
        return value

    # 视觉校对独立配置；留空密钥时保持现有文字AI/规则导入。
    VISION_AI_PROVIDER: Literal["openai", "anthropic", "dashscope"] = "openai"
    VISION_AI_API_KEY: SecretStr = SecretStr("")
    VISION_AI_API_BASE: str = ""
    VISION_AI_MODEL: str = ""
    VISION_AI_MAX_QUESTIONS: int = Field(default=50, ge=1, le=100)
    VISION_AI_CONCURRENCY: int = Field(default=3, ge=1, le=5)
    VISION_AI_TIMEOUT_SECONDS: float = Field(default=45, gt=0, le=120)
    VISION_AI_TOTAL_TIMEOUT_SECONDS: float = Field(default=90, gt=0, le=180)

    # -------------------- 水印 --------------------
    WATERMARK_ENABLED: bool = True
    WATERMARK_OPACITY: float = 0.08     # PDF 水印透明度
    WATERMARK_IMAGE_OPACITY: float = 0.12  # 图片水印透明度

    # -------------------- 安全 --------------------
    SECRET_KEY: str = Field(default_factory=lambda: secrets.token_urlsafe(48))
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 480
    INITIAL_ADMIN_USERNAME: str = Field(default="admin", min_length=1, max_length=50)
    INITIAL_ADMIN_PASSWORD: SecretStr | None = None

    @field_validator("INITIAL_ADMIN_PASSWORD", mode="before")
    @classmethod
    def empty_initial_admin_password_is_unset(cls, value):
        """Compose 的空可选变量表示未提供，而不是一个空口令。"""

        if value is None:
            return None
        plain = value.get_secret_value() if isinstance(value, SecretStr) else str(value)
        return None if not plain.strip() else value

    # 部署在反向代理（Nginx 等）之后设为 true，
    # 限流按 X-Forwarded-For 首段取真实客户端 IP，避免所有用户共享代理 IP 被限。
    # 仅在可信代理环境下开启（否则客户端可伪造该头绕过限流）。
    TRUST_PROXY: bool = False

    @field_validator('SQLITE_PATH', 'UPLOAD_DIR', 'THUMB_DIR', 'BACKUP_DIR', 'LOG_DIR',
                     'TEMPLATE_DIR', 'EXPORT_TASK_DIR')
    @classmethod
    def anchor_storage_path(cls, value: str) -> str:
        return str(application_path(value))

    # ============================================================
    # 计算属性
    # ============================================================
    @property
    def env_file_paths(self) -> tuple[Path, ...]:
        return self._env_file_paths

    @property
    def sqlite_db_path(self) -> Path:
        """Resolve the configured target without creating a database or directory."""
        return application_path(self.SQLITE_PATH)

    @property
    def database_url(self) -> str:
        """根据 DB_TYPE 返回 SQLAlchemy 连接字符串。

        SQLite:  sqlite+aiosqlite:///./data/question_bank.db
        MySQL:   mysql+aiomysql://user:pass@host:port/db
        """
        if self.DB_TYPE == "sqlite":
            db_path = self.sqlite_db_path
            db_path.parent.mkdir(parents=True, exist_ok=True)
            return f"sqlite+aiosqlite:///{db_path}"
        elif self.DB_TYPE == "mysql":
            return (
                f"mysql+aiomysql://{self.MYSQL_USER}:{self.MYSQL_PASSWORD}"
                f"@{self.MYSQL_HOST}:{self.MYSQL_PORT}/{self.MYSQL_DATABASE}"
            )
        raise ValueError(f"不支持的数据库类型: {self.DB_TYPE}")

    @property
    def thumb_dir_path(self) -> Path:
        """缩略图缓存目录（按需创建）。"""
        p = application_path(self.THUMB_DIR)
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def log_dir_path(self) -> Path:
        """日志目录的 Path 对象。"""
        p = application_path(self.LOG_DIR)
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def export_task_dir_path(self) -> Path:
        """Resolve private task storage without creating files or directories."""
        if not self.EXPORT_TASK_DIR.strip():
            raise ValueError('导出任务目录不能为空')
        root = application_path(self.EXPORT_TASK_DIR).resolve()
        for public in (application_path(self.UPLOAD_DIR).resolve(), application_path(self.BACKUP_DIR).resolve()):
            if root.is_relative_to(public) or public.is_relative_to(root):
                raise ValueError('导出任务目录必须与上传和备份目录独立')
        return root

    @property
    def upload_dir_path(self) -> Path:
        """上传目录的 Path 对象。"""
        p = application_path(self.UPLOAD_DIR)
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def backup_dir_path(self) -> Path:
        """备份目录的 Path 对象。"""
        p = application_path(self.BACKUP_DIR)
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def template_dir_path(self) -> Path:
        """模板目录的 Path 对象。"""
        p = application_path(self.TEMPLATE_DIR)
        return p


# 全局单例
settings = Settings()
