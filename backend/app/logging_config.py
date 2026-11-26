"""日志配置 — 基于 loguru 的结构化日志。

特性：
- 控制台彩色输出（开发友好）
- 文件输出（按日轮转，保留 30 天）
- 拦截标准 logging 库，统一到 loguru
- 支持 request_id 上下文绑定
"""

from __future__ import annotations

import logging
import sys

from loguru import logger

from app.config import settings

# ------------------------------------------------------------
# 移除默认 handler + 设置默认 extra
# ------------------------------------------------------------
logger.remove()
logger.configure(extra={"request_id": "-"})

# ------------------------------------------------------------
# 日志格式
# ------------------------------------------------------------
LOG_FORMAT = (
    "<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | "
    "<level>{level: <8}</level> | "
    "<cyan>{extra[request_id]: <36}</cyan> | "
    "<cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> | "
    "<level>{message}</level>"
)

# 精简版（无 request_id 时用占位符）
LOG_FORMAT_SIMPLE = (
    "<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | "
    "<level>{level: <8}</level> | "
    "<dim>{extra[request_id]: <36}</dim> | "
    "<cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> | "
    "<level>{message}</level>"
)


# ------------------------------------------------------------
# 控制台输出（彩色）
# ------------------------------------------------------------
logger.add(
    sys.stderr,
    format=LOG_FORMAT_SIMPLE,
    level="DEBUG" if settings.DEBUG else "INFO",
    colorize=True,
    backtrace=True,
    diagnose=False,
    enqueue=True,  # 非阻塞写入
)

# ------------------------------------------------------------
# 文件输出（按日轮转，保留 30 天）
# ------------------------------------------------------------
_log_dir = settings.log_dir_path  # E:/WorkBuddyLogs/question-bank/

logger.add(
    _log_dir / "app_{time:YYYY-MM-DD}.log",
    format=LOG_FORMAT,
    level="INFO",
    rotation="00:00",        # 每日午夜轮转
    retention="30 days",     # 保留 30 天
    compression="zip",       # 轮转后压缩
    encoding="utf-8",
    enqueue=True,
    backtrace=True,
    diagnose=False,
)

# 错误日志单独输出
logger.add(
    _log_dir / "error_{time:YYYY-MM-DD}.log",
    format=LOG_FORMAT,
    level="ERROR",
    rotation="00:00",
    retention="90 days",
    compression="zip",
    encoding="utf-8",
    enqueue=True,
    backtrace=True,
    diagnose=False,
)


# ------------------------------------------------------------
# 拦截标准 logging → loguru
# ------------------------------------------------------------

class InterceptHandler(logging.Handler):
    """将标准库 logging 日志转发到 loguru。"""

    def emit(self, record: logging.LogRecord) -> None:
        # Uvicorn access records contain the raw path and query string.
        # The request middleware emits a sanitized route-template record.
        if record.name == "uvicorn.access":
            return
        if record.name == "uvicorn.error" and record.exc_info:
            # Uvicorn's ASGI traceback can include path parameters and locals.
            logger.error("Uvicorn error ({})", record.exc_info[0].__name__)
            return
        level = logger.level(record.levelname).name
        frame = logging.currentframe()
        depth = 2
        while frame and frame.f_code.co_filename == logging.__file__:
            frame = frame.f_back
            depth += 1
        logger.opt(depth=depth, exception=record.exc_info).log(
            level, record.getMessage()
        )


def _intercept_standard_logging() -> None:
    """配置标准 logging 拦截到 loguru。"""
    logging.basicConfig(handlers=[InterceptHandler()], level=0, force=True)

    # 拦截所有已注册 logger
    for logger_name in list(logging.root.manager.loggerDict):
        lib_logger = logging.getLogger(logger_name)
        lib_logger.handlers = [InterceptHandler()]
        lib_logger.propagate = False

    # Uvicorn 日志
    for uvicorn_logger in ("uvicorn", "uvicorn.access", "uvicorn.error"):
        ul = logging.getLogger(uvicorn_logger)
        ul.handlers = [InterceptHandler()]
        ul.propagate = False


def setup_logging() -> None:
    """初始化日志系统（在应用启动时调用）。"""
    _intercept_standard_logging()
    logger.bind(request_id="-").info(
        "日志系统初始化完成 | 应用: {} v{} | DEBUG: {}",
        settings.APP_NAME,
        settings.APP_VERSION,
        settings.DEBUG,
    )
