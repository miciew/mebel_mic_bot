"""HTTP-only settings; importing this module does not start the bot."""
from dataclasses import dataclass, field
import os
import secrets
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Settings:
    cors_origins: tuple[str, ...] = ()
    refresh_interval: float = 150
    search_workers: int = 2
    search_timeout: float = 30
    cursor_secret: bytes = field(default_factory=lambda: secrets.token_bytes(32), repr=False)

    def __post_init__(self):
        for origin in self.cors_origins:
            parts = urlsplit(origin)
            if (parts.scheme not in ("http", "https") or not parts.netloc
                    or parts.path or parts.query or parts.fragment or parts.username
                    or "*" in origin):
                raise ValueError("API_CORS_ORIGINS must contain explicit HTTP(S) origins")
        if not 1 <= self.refresh_interval <= 86400:
            raise ValueError("API_REFRESH_INTERVAL must be between 1 and 86400")
        if not 1 <= self.search_workers <= 16 or not 0 < self.search_timeout <= 300:
            raise ValueError("Invalid API search limits")
        if len(self.cursor_secret) < 32:
            raise ValueError("API_CURSOR_SECRET must contain at least 32 bytes")

    @classmethod
    def from_env(cls):
        # The bot already loads .env through config; load it here before reading API options too.
        from dotenv import load_dotenv
        load_dotenv()
        secret = os.environ.get("API_CURSOR_SECRET")
        return cls(
            cors_origins=tuple(value.strip() for value in os.getenv("API_CORS_ORIGINS", "").split(",") if value.strip()),
            refresh_interval=float(os.getenv("API_REFRESH_INTERVAL", "150")),
            search_workers=int(os.getenv("API_SEARCH_WORKERS", "2")),
            search_timeout=float(os.getenv("API_SEARCH_TIMEOUT", "30")),
            cursor_secret=secret.encode() if secret is not None else secrets.token_bytes(32),
        )
