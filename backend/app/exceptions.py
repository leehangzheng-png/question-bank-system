"""统一异常类 — 替代裸 raise ValueError。"""

from __future__ import annotations


class MigrationAuditRequiredError(RuntimeError):
    """Schema/data ambiguity must stop startup in every environment."""


class AppError(Exception):
    """应用基础异常。

    Attributes:
        status_code: HTTP 状态码。
        detail: 错误描述。
    """

    status_code: int = 500

    def __init__(self, detail: str = "服务器内部错误"):
        self.detail = detail
        super().__init__(detail)


class NotFoundError(AppError):
    """资源不存在 (404)。"""

    status_code = 404


class ConflictError(AppError):
    """资源冲突 (409)，如名称重复。"""

    status_code = 409


class AnalysisConflictError(ConflictError):
    """Public retry classification without exposing internal analysis data."""

    def __init__(self, detail: str, error_code: str, *, retryable: bool = False):
        super().__init__(detail)
        self.public_data = {"error_code": error_code, "retryable": retryable}


class BadRequestError(AppError):
    """请求参数错误 (400)。"""

    status_code = 400


class PayloadTooLargeError(AppError):
    """上传或处理请求超过资源预算 (413)。"""

    status_code = 413


class UnauthorizedError(AppError):
    """未认证 (401)。"""

    status_code = 401


class ForbiddenError(AppError):
    """无权限 (403)。"""

    status_code = 403


class ValidationError(AppError):
    """数据校验失败 (422)。"""

    status_code = 422


class QueueFullError(AppError):
    """导出任务容量已满。"""

    status_code = 429


class ServiceUnavailableError(AppError):
    """任务服务尚未就绪或维护中。"""

    status_code = 503


class GatewayTimeoutError(AppError):
    """兼容导出等待超时。"""
    status_code = 504


class ClientDisconnectedError(AppError):
    """兼容请求已断开且导出清理完成。"""
    status_code = 499
