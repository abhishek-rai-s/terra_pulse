"""Opt-in access control for sharing a locally running TerraPulse through a public tunnel.

Enabled only when TERRAPULSE_PUBLIC_MODE=1 (set by scripts\\share.ps1). Without it nothing here is
installed and local development behaves exactly as before.

Environment:
  TERRAPULSE_ACCESS_CODE  required in public mode; viewers enter it as the browser's Basic-auth password.
  TERRAPULSE_ADMIN_CODE   optional; sent as the X-TerraPulse-Admin header to use admin-only endpoints.
"""
from __future__ import annotations

import base64
import binascii
import hmac
import logging
import os
import time
from collections import defaultdict, deque

log = logging.getLogger("terrapulse.public")

REALM = 'Basic realm="TerraPulse", charset="UTF-8"'
HIDDEN_PREFIXES = ("/api/docs", "/api/redoc", "/api/openapi.json")
HIDDEN_PATHS = {"/api/health/gee"}
ADMIN_ROUTES = {("GET", "/api/analyses"), ("POST", "/api/water/cache")}
MAX_BODY_BYTES = 6_000_000
FAIL_LIMIT, FAIL_WINDOW_S = 10, 60.0


def public_mode_enabled(env=os.environ) -> bool:
    return env.get("TERRAPULSE_PUBLIC_MODE", "").strip().lower() in {"1", "true", "yes", "on"}


class _BodyTooLarge(Exception):
    pass


class PublicAccessMiddleware:
    def __init__(self, app, access_code: str | None = None, admin_code: str | None = None,
                 max_body_bytes: int = MAX_BODY_BYTES):
        access_code = os.environ.get("TERRAPULSE_ACCESS_CODE", "") if access_code is None else access_code
        admin_code = os.environ.get("TERRAPULSE_ADMIN_CODE", "") if admin_code is None else admin_code
        if len(access_code) < 8:
            raise RuntimeError("Public mode requires TERRAPULSE_ACCESS_CODE with at least 8 characters.")
        if admin_code and admin_code == access_code:
            raise RuntimeError("TERRAPULSE_ADMIN_CODE must differ from TERRAPULSE_ACCESS_CODE.")
        self.app, self.max_body_bytes = app, max_body_bytes
        self._access, self._admin = access_code.encode(), admin_code.encode()
        self._failures: dict[str, deque[float]] = defaultdict(deque)

    @staticmethod
    def _headers(scope) -> dict[str, str]:
        return {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}

    def _client(self, scope, headers) -> str:
        return headers.get("cf-connecting-ip") or (scope.get("client") or ("unknown",))[0]

    def _blocked(self, client: str) -> bool:
        window = self._failures[client]
        now = time.monotonic()
        while window and now - window[0] > FAIL_WINDOW_S:
            window.popleft()
        return len(window) >= FAIL_LIMIT

    def _authorized(self, headers) -> bool:
        value = headers.get("authorization", "")
        if not value.lower().startswith("basic "):
            return False
        try:
            decoded = base64.b64decode(value[6:].strip(), validate=True)
        except (binascii.Error, ValueError):
            return False
        return hmac.compare_digest(decoded.partition(b":")[2], self._access)

    def _is_admin(self, headers) -> bool:
        supplied = headers.get("x-terrapulse-admin", "").encode()
        return bool(self._admin) and hmac.compare_digest(supplied, self._admin)

    @staticmethod
    async def _respond(send, status, body=b"", headers=()):
        await send({"type": "http.response.start", "status": status, "headers": [
            (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
            (b"cache-control", b"no-store"), *headers]})
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        if scope["type"] != "http":
            # TerraPulse has no WebSocket endpoints; refuse them rather than bypass authentication.
            await receive()
            return await send({"type": "websocket.close", "code": 1008})

        headers = self._headers(scope)
        client = self._client(scope, headers)
        if self._blocked(client):
            return await self._respond(send, 429, b'{"detail":"Too many failed attempts. Try again later."}',
                                       [(b"retry-after", str(int(FAIL_WINDOW_S)).encode())])
        if not self._authorized(headers):
            self._failures[client].append(time.monotonic())
            return await self._respond(send, 401, b'{"detail":"Access code required."}',
                                       [(b"www-authenticate", REALM.encode())])
        self._failures.pop(client, None)

        method, path = scope["method"].upper(), scope["path"].rstrip("/") or "/"
        if path in HIDDEN_PATHS or path.startswith(HIDDEN_PREFIXES):
            return await self._respond(send, 404, b'{"detail":"Not found"}')
        if (method, path) in ADMIN_ROUTES and not self._is_admin(headers):
            return await self._respond(send, 404, b'{"detail":"Not found"}')
        if method == "POST" and path == "/api/jobs/cancel-all" and not self._is_admin(headers):
            # The UI's "clear" button calls this; viewers must not cancel other people's jobs.
            return await self._respond(send, 200, b'{"cancelled":0,"requested":0}')

        declared = headers.get("content-length", "")
        if declared.isdigit() and int(declared) > self.max_body_bytes:
            return await self._respond(send, 413, b'{"detail":"Request body too large"}')

        received, started = 0, False

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_body_bytes:
                    raise _BodyTooLarge
            return message

        async def secured_send(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                names = {k.lower() for k, _ in message["headers"]}
                extra = [(k, v) for k, v in (
                    (b"x-content-type-options", b"nosniff"), (b"x-frame-options", b"DENY"),
                    (b"referrer-policy", b"no-referrer")) if k not in names]
                message = {**message, "headers": [*message["headers"], *extra]}
            await send(message)

        try:
            await self.app(scope, limited_receive, secured_send)
        except _BodyTooLarge:
            if not started:
                await self._respond(send, 413, b'{"detail":"Request body too large"}')
