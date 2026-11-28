"""ASGI middleware: static bearer token.

Accepted are either
  * the header `Authorization: Bearer <token>` on <mcp_path> (preferred), or
  * only if enabled (MCP_ALLOW_TOKEN_IN_PATH): the secret path <mcp_path>/<token>,
    rewritten internally to <mcp_path>, for clients that cannot send custom headers.
    Off by default because URLs end up in proxy logs and browser history.
Everything else gets 401 / 404.
"""

from __future__ import annotations

import hmac
import json
import logging

log = logging.getLogger(__name__)

MIN_TOKEN_LENGTH = 24


def _eq(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


class BearerAuthMiddleware:
    def __init__(self, app, token: str, mcp_path: str = "/mcp", allow_token_in_path: bool = False):
        if len(token) < MIN_TOKEN_LENGTH:
            raise ValueError(
                f"MCP_BEARER_TOKEN is missing or too short (at least {MIN_TOKEN_LENGTH} characters). "
                "Run 'anki-mcp setup' to generate one."
            )
        self.app = app
        self.token = token
        self.mcp_path = mcp_path.rstrip("/")
        self.allow_token_in_path = allow_token_in_path

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":  # lifespan
            return await self.app(scope, receive, send)

        path: str = scope.get("path", "")
        prefix = self.mcp_path + "/"

        if path in (self.mcp_path, prefix):
            if self._header_ok(scope):
                return await self.app(scope, receive, send)
            return await self._reject(send, 401, "unauthorized")

        if self.allow_token_in_path and path.startswith(prefix):
            secret = path[len(prefix):].rstrip("/")
            if secret and _eq(secret, self.token):
                scope = dict(scope, path=self.mcp_path, raw_path=self.mcp_path.encode())
                return await self.app(scope, receive, send)
            return await self._reject(send, 404, "not found")

        return await self._reject(send, 404, "not found")

    def _header_ok(self, scope) -> bool:
        for name, value in scope.get("headers", []):
            if name == b"authorization":
                scheme, _, cred = value.decode("latin-1").partition(" ")
                return scheme.lower() == "bearer" and _eq(cred.strip(), self.token)
        return False

    @staticmethod
    async def _reject(send, status: int, message: str) -> None:
        body = json.dumps({"error": message}).encode()
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
