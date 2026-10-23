"""Authenticated continuation positions bound to a catalog snapshot and request."""
import base64
import hashlib
import hmac
import json

from api.errors import ApiError


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":"), allow_nan=False).encode()).hexdigest()


class Cursors:
    def __init__(self, secret):
        self.secret = secret

    def encode(self, offset, snapshot, scope):
        data = json.dumps({"v": 1, "offset": offset, "snapshot": snapshot, "scope": scope},
                          sort_keys=True, separators=(",", ":")).encode()
        signature = hmac.digest(self.secret, data, "sha256")
        return base64.urlsafe_b64encode(signature + data).decode().rstrip("=")

    def decode(self, token, snapshot, scope):
        try:
            raw = base64.b64decode(token + "=" * (-len(token) % 4), altchars=b"-_", validate=True)
            signature, data = raw[:32], raw[32:]
            if not hmac.compare_digest(signature, hmac.digest(self.secret, data, "sha256")):
                raise ValueError
            payload = json.loads(data)
            if payload.get("v") != 1 or type(payload.get("offset")) is not int or payload["offset"] <= 0:
                raise ValueError
        except (ValueError, TypeError, KeyError, UnicodeError):
            raise ApiError(422, "INVALID_CURSOR", "Некорректный курсор") from None
        if payload.get("scope") != scope:
            raise ApiError(422, "CURSOR_MISMATCH", "Начните загрузку заново после изменения условий")
        if payload.get("snapshot") != snapshot:
            raise ApiError(409, "CURSOR_EXPIRED", "Каталог обновился. Начните загрузку заново")
        return payload["offset"]
