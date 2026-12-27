"""Per-run token authentication, cookie sessions, origin checks, export tokens."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from http.cookies import SimpleCookie
from urllib.parse import urlparse


COOKIE_NAME = "linumac_session"


class AuthManager:
    def __init__(self, token: str | None = None, *, secure_cookie: bool = False):
        self.token = token or secrets.token_urlsafe(32)
        self.secure_cookie = secure_cookie
        self.session_value = self._derive("session")

    def _derive(self, purpose: str) -> str:
        return hmac.new(
            self.token.encode("utf-8"), f"linumac:{purpose}".encode("utf-8"), hashlib.sha256
        ).hexdigest()

    def export_token(self, artifact_id: str) -> str:
        return hmac.new(
            self.token.encode("utf-8"), f"linumac:export:{artifact_id}".encode("utf-8"), hashlib.sha256
        ).hexdigest()

    def verify_export_token(self, artifact_id: str, token: str | None) -> bool:
        if not token:
            return False
        return hmac.compare_digest(self.export_token(artifact_id), token)

    def check_token(self, token: str | None) -> bool:
        if not token:
            return False
        return hmac.compare_digest(self.token, token)

    def check_session(self, session: str | None) -> bool:
        if not session:
            return False
        return hmac.compare_digest(self.session_value, session)

    def bearer_from_header(self, authorization: str | None) -> str | None:
        if not authorization:
            return None
        parts = authorization.split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            return parts[1].strip()
        return None

    def cookie_from_header(self, cookie_header: str | None) -> str | None:
        if not cookie_header:
            return None
        try:
            jar = SimpleCookie()
            jar.load(cookie_header)
        except Exception:  # noqa: BLE001
            return None
        morsel = jar.get(COOKIE_NAME)
        return morsel.value if morsel else None

    def is_authenticated(self, headers: dict[str, str], query_token: str | None = None) -> bool:
        lowered = {k.lower(): v for k, v in headers.items()}
        if self.check_token(self.bearer_from_header(lowered.get("authorization"))):
            return True
        if self.check_session(self.cookie_from_header(lowered.get("cookie"))):
            return True
        if query_token and self.check_token(query_token):
            return True
        return False

    def cookie_header(self) -> str:
        attrs = [f"{COOKIE_NAME}={self.session_value}", "HttpOnly", "SameSite=Strict", "Path=/"]
        if self.secure_cookie:
            attrs.append("Secure")
        return "; ".join(attrs)

    def origin_allowed(self, origin: str | None, host_header: str | None) -> bool:
        """Allow missing Origin (CLI/tests) or same-origin browser requests."""
        if not origin:
            return True
        try:
            parsed = urlparse(origin)
        except ValueError:
            return False
        if not parsed.netloc:
            return False
        allowed_hosts: set[str] = set()
        if host_header:
            allowed_hosts.add(host_header.lower())
        for h in ("127.0.0.1", "localhost", "[::1]"):
            allowed_hosts.add(h)
        origin_host = parsed.netloc.lower()
        origin_hostname = (parsed.hostname or "").lower()
        if origin_host in allowed_hosts:
            return True
        if host_header:
            host_only = host_header.lower().rsplit(":", 1)[0] if not host_header.startswith("[") else host_header.lower()
            if origin_hostname == host_only:
                return True
        return False
