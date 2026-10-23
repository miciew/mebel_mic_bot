"""Bound multipart bytes before Starlette spools an upload to disk."""
from starlette.exceptions import HTTPException

from api.errors import error_response
from services.photo_worker import MAX_IMAGE_BYTES

MAX_MULTIPART_BYTES = MAX_IMAGE_BYTES + 1024 * 1024


class PhotoUploadLimit:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] != "/api/photo-search" or scope["method"] != "POST":
            return await self.app(scope, receive, send)
        response = error_response(413, "PHOTO_TOO_LARGE", "Отправьте фотографию размером до 10 МБ")
        headers = dict(scope.get("headers", []))
        try:
            if int(headers.get(b"content-length", b"0")) > MAX_MULTIPART_BYTES:
                return await response(scope, receive, send)
        except ValueError:
            pass
        size, exceeded = 0, False
        async def bounded_receive():
            nonlocal size, exceeded
            message = await receive()
            if message["type"] == "http.request":
                size += len(message.get("body", b""))
                if size > MAX_MULTIPART_BYTES:
                    exceeded = True
                    raise HTTPException(413)
            return message
        async def bounded_send(message):
            if not exceeded:
                await send(message)
        await self.app(scope, bounded_receive, bounded_send)
        if exceeded:
            await response(scope, receive, send)
