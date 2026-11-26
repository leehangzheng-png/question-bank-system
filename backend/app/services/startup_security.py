"""启动凭据安全策略与首次管理员引导。"""

from __future__ import annotations

from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.models.user import User
from app.services.auth_service import hash_password, verify_password
from app.services.password_work import run_password_work


_KNOWN_WEAK_SECRETS = frozenset(
    {
        "change-this-to-a-random-secret-key",
        "changeme",
        "secret",
    }
)
_MIN_SECRET_LENGTH = 32
_MIN_INITIAL_PASSWORD_LENGTH = 16
_MAX_BCRYPT_PASSWORD_BYTES = 72
_KNOWN_WEAK_PASSWORDS = frozenset(
    {
        "admin",
        "admin123456",
        "change-me-now",
        "password",
    }
)


class StartupSecurityError(RuntimeError):
    """启动凭据不满足安全策略。"""


def validate_startup_security(config: Settings) -> None:
    """在数据库初始化前验证部署约束和凭据安全配置。"""

    if config.APP_WORKER_COUNT != 1:
        raise StartupSecurityError(
            "当前部署仅支持 APP_WORKER_COUNT=1；请在启动前修正 worker 配置"
        )

    secret_is_explicit = "SECRET_KEY" in config.model_fields_set
    secret = config.SECRET_KEY
    if config.APP_ENV == "production" and not secret_is_explicit:
        raise StartupSecurityError(
            "生产环境必须显式配置高熵 SECRET_KEY"
        )
    if not secret_is_explicit and config.APP_ENV != "production":
        # 非生产环境允许随机密钥（开发方便），但重启即换密钥、所有已发令牌失效，
        # 这个后果必须显式说出来，否则会被当成"莫名其妙掉登录"。
        logger.warning(
            "SECRET_KEY 未显式配置：本进程使用随机密钥，重启后所有已发令牌失效；"
            "需要跨重启保持登录时请写入 backend/.env"
        )
    if secret_is_explicit and (
        len(secret.strip()) < _MIN_SECRET_LENGTH
        or len(set(secret)) < 8
        or secret.strip().lower() in _KNOWN_WEAK_SECRETS
    ):
        raise StartupSecurityError(
            "SECRET_KEY 必须至少 32 个字符、具有足够字符多样性且不能使用已知占位值"
        )

    if not config.INITIAL_ADMIN_USERNAME.strip():
        raise StartupSecurityError("INITIAL_ADMIN_USERNAME 不能为空白")

    if config.INITIAL_ADMIN_PASSWORD is not None:
        _validated_initial_password(config)


def _validated_initial_password(config: Settings) -> str:
    configured = config.INITIAL_ADMIN_PASSWORD
    if configured is None:
        raise StartupSecurityError(
            "空数据库首次启动必须显式配置 INITIAL_ADMIN_PASSWORD"
        )
    password = configured.get_secret_value()
    if (
        len(password) < _MIN_INITIAL_PASSWORD_LENGTH
        or len(password.encode("utf-8")) > _MAX_BCRYPT_PASSWORD_BYTES
        or password.strip().lower() in _KNOWN_WEAK_PASSWORDS
    ):
        raise StartupSecurityError(
            "INITIAL_ADMIN_PASSWORD 必须至少 16 个字符、不超过 72 字节且不能使用公开默认值"
        )
    return password


async def ensure_initial_admin(
    session_factory: async_sessionmaker[AsyncSession],
    config: Settings,
) -> bool:
    """仅在库中尚无管理员时使用显式一次性口令创建管理员。"""

    async with session_factory() as session:
        existing_admins = list(
            (
                await session.scalars(select(User).where(User.role == "admin"))
            ).all()
        )
        legacy_admins = [
            admin
            for admin in existing_admins
            if await run_password_work(verify_password, "admin123456", admin.password_hash)
        ]
        if legacy_admins:
            if len(legacy_admins) != 1:
                raise StartupSecurityError(
                    "发现多个使用公开默认口令的管理员，必须逐一离线重置"
                )
            password = _validated_initial_password(config)
            legacy_admins[0].password_hash = await run_password_work(hash_password, password)
            await session.commit()
            logger.warning(
                "已轮换旧版默认管理员口令: username={}",
                legacy_admins[0].username,
            )
            return False

        if existing_admins:
            return False

        password = _validated_initial_password(config)
        username = config.INITIAL_ADMIN_USERNAME.strip()
        if not username:
            raise StartupSecurityError("INITIAL_ADMIN_USERNAME 不能为空白")
        existing_username = await session.scalar(
            select(User).where(User.username == username).limit(1)
        )
        if existing_username is not None:
            raise StartupSecurityError(
                "INITIAL_ADMIN_USERNAME 已被非管理员账户占用"
            )

        session.add(
            User(
                username=username,
                password_hash=await run_password_work(hash_password, password),
                role="admin",
            )
        )
        await session.commit()
        logger.info("已创建首次管理员: username={}", username)
        return True
