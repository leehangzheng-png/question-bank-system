"""Bound upload request bodies before multipart buffering/spooling."""
from __future__ import annotations

import uuid

from starlette.formparsers import MultiPartException
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.config import settings


class _BodyBudgetExceeded(MultiPartException):
    """Uses the parser's error path so partially spooled files are closed."""


class UploadRequestBudgetMiddleware:
    def __init__(self, app: ASGIApp, receive_only: bool = False) -> None:
        self.app = app
        self.receive_only = receive_only

    @staticmethod
    def _limit(scope: Scope) -> int | None:
        if scope.get("method") != "POST":
            return None
        path = scope.get("path", "")
        root = scope.get("root_path", "")
        if root and path.startswith(root + "/"):
            path = path[len(root):]
        if path.startswith('/api/v1/'):
            path = '/api/' + path.removeprefix('/api/v1/')
        path = path.rstrip("/")
        if path in ("/api/exchange/preview", "/api/exchange/confirm"):
            file_mb = 30
        elif path in ("/api/imports/preview", "/api/imports/confirm"):
            file_mb = settings.IMPORT_MAX_UPLOAD_MB
        elif path == "/api/imports/smart-doc":
            file_mb = settings.SMART_DOC_MAX_UPLOAD_MB
        elif (path.startswith("/api/images/upload/")
              and path.removeprefix("/api/images/upload/")
              and "/" not in path.removeprefix("/api/images/upload/")):
            # FastAPI parses multipart before validating integer path params.
            file_mb = settings.MAX_UPLOAD_SIZE_MB
        else:
            return None
        return file_mb * 1024 * 1024 + settings.UPLOAD_FORM_OVERHEAD_KB * 1024

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        limit = self._limit(scope) if scope["type"] == "http" else None
        if limit is None:
            await self.app(scope, receive, send)
            return
        state = scope.setdefault("state", {})
        flag = "upload_body_budget_exceeded"
        if self.receive_only:
            # This layer is immediately next to the parser. Raising here
            # preserves MultiPartException across BaseHTTPMiddleware
            # task groups, so Starlette closes every partial file.
            total = 0
            async def parser_receive() -> Message:
                nonlocal total
                message = await receive()
                if message["type"] == "http.request":
                    total += len(message.get("body", b""))
                    if total > limit:
                        state[flag] = True
                        raise _BodyBudgetExceeded("上传请求体超过大小限制")
                return message
            await self.app(scope, parser_receive, send)
            return
        state[flag] = False
        lengths = [value for name, value in scope.get("headers", [])
                   if name.lower() == b"content-length"]
        if lengths:
            try:
                if len(lengths) != 1 or not lengths[0].isdigit():
                    raise ValueError("Invalid Content-Length")
                declared = int(lengths[0])
            except ValueError:
                await self._reject(scope, receive, send, 400, "请求长度声明无效")
                return
            if declared > limit:
                await self._reject(scope, receive, send, 413, "上传请求体超过大小限制")
                return

        async def guarded_receive() -> Message:
            if state[flag]:
                return {"type": "http.disconnect"}
            return await receive()

        async def guarded_send(message: Message) -> None:
            if not state[flag]:
                await send(message)

        await self.app(scope, guarded_receive, guarded_send)
        if state[flag]:
            await self._reject(scope, receive, send, 413, "上传请求体超过大小限制")

    @staticmethod
    async def _reject(scope: Scope, receive: Receive, send: Send,
                      status: int, message: str) -> None:
        request_id = scope.get("state", {}).get("request_id")
        if not request_id:
            raw_id = next((value for name, value in scope.get("headers", [])
                           if name.lower() == b"x-request-id"), b"")
            try:
                request_id = str(uuid.UUID(raw_id.decode("ascii")))
            except (ValueError, UnicodeDecodeError):
                request_id = str(uuid.uuid4())
        response = JSONResponse(status_code=status,
                                headers={"X-Request-ID": request_id}, content={
            "code": status, "msg": message, "data": None,
            "request_id": request_id,
        })
        await response(scope, receive, send)
