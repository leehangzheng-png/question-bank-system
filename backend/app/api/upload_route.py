"""Upload-form adapter closes partial files on malformed or interrupted parsing."""
from __future__ import annotations

from fastapi import HTTPException, Request, params
from fastapi.routing import APIRoute

from app.api.route_commit import CommitRoute
from loguru import logger
from python_multipart.exceptions import MultipartParseError
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import ClientDisconnect


class _CleanupMultipartParser(MultiPartParser):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._complete = False

    def on_end(self) -> None:
        self._complete = True
        super().on_end()

    async def parse(self):
        try:
            result = await super().parse()
            if not self._complete:
                raise MultiPartException("上传表单不完整，缺少结束边界")
            return result
        except BaseException:
            # Starlette's default parser closes files only for MultiPartException.
            # Include low-level parse errors, disconnects and task cancellation.
            for file in self._files_to_close_on_error:
                try:
                    file.close()
                except OSError as exc:
                    logger.warning("上传表单失败后的临时文件关闭失败: {}", type(exc).__name__)
            raise


class SafeUploadRoute(CommitRoute):
    def get_route_handler(self):
        original = super().get_route_handler()
        if not self.body_field or not isinstance(self.body_field.field_info, params.Form):
            return original

        async def handle(request: Request):
            content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if content_type == "multipart/form-data":
                parser = _CleanupMultipartParser(request.headers, request.stream())
                try:
                    # Per-request cache adapter: FastAPI reuses this FormData and
                    # its own exit stack closes successful/validated uploads.
                    request._form = await parser.parse()
                except MultiPartException as exc:
                    raise HTTPException(status_code=400, detail=exc.message) from exc
                except (MultipartParseError, ClientDisconnect) as exc:
                    raise HTTPException(status_code=400, detail="文件上传表单格式无效或已中断") from exc
            return await original(request)

        return handle
