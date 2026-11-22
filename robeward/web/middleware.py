"""ASGI middleware: Host/Origin checks, security headers and request body limits."""

import ipaddress
import socket
from urllib.parse import urlsplit

from starlette.types import ASGIApp, Message, Receive, Scope, Send

CSP = (
    "default-src 'self'; "
    "img-src 'self' data: blob:; "
    "script-src 'self'; "
    "style-src 'self'; "
    "worker-src 'self' blob:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'self'"
)

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def _split_host(value: str) -> str:
    """Hostname part of a Host header value (without port, brackets stripped)."""
    value = value.strip().lower()
    if value.startswith("["):
        return value[1:].split("]", 1)[0]
    if value.count(":") == 1:
        return value.split(":", 1)[0]
    return value


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


class HostOriginMiddleware:
    """Reject unknown Host headers (DNS rebinding) and cross-site mutating requests (CSRF)."""

    def __init__(self, app: ASGIApp, allowed_hosts: list[str] | None = None) -> None:
        self.app = app
        names = {"localhost", "testserver"}
        try:
            hostname = socket.gethostname().lower()
            names |= {hostname, f"{hostname}.local", hostname.split(".")[0]}
        except OSError:
            pass
        for entry in allowed_hosts or []:
            names.add(_split_host(entry))
        self.allowed = names

    def host_allowed(self, host: str) -> bool:
        name = _split_host(host)
        return bool(name) and (name in self.allowed or _is_ip(name))

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        host = headers.get("host", "")
        if not self.host_allowed(host):
            await _plain(send, 400, "Neplatná hlavička Host.")
            return
        if scope["method"] not in SAFE_METHODS:
            if headers.get("sec-fetch-site") == "cross-site":
                await _plain(send, 403, "Požadavek z jiného webu byl odmítnut.")
                return
            origin = headers.get("origin")
            if origin and origin != "null":
                origin_host = urlsplit(origin).netloc.lower()
                if origin_host != host.lower():
                    await _plain(send, 403, "Požadavek z jiného webu byl odmítnut.")
                    return
            elif origin == "null":
                await _plain(send, 403, "Požadavek z jiného webu byl odmítnut.")
                return
        await self.app(scope, receive, send)


class SecurityHeadersMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                present = {k.lower() for k, _ in headers}
                extra = {
                    b"content-security-policy": CSP.encode(),
                    b"x-content-type-options": b"nosniff",
                    b"referrer-policy": b"same-origin",
                    b"x-frame-options": b"SAMEORIGIN",
                }
                for key, value in extra.items():
                    if key not in present:
                        headers.append((key, value))
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_with_headers)


class BodyLimitMiddleware:
    """Reject request bodies larger than ``max_bytes``, also while the body streams in."""

    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self.app = app
        # Allow some room for multipart framing and form fields around a maximal file.
        self.max_bytes = max_bytes + 1024 * 1024

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] in SAFE_METHODS:
            await self.app(scope, receive, send)
            return
        for key, value in scope["headers"]:
            if key.lower() == b"content-length":
                try:
                    if int(value) > self.max_bytes:
                        await _plain(send, 413, "Soubor je příliš velký.")
                        return
                except ValueError:
                    await _plain(send, 400, "Neplatná délka požadavku.")
                    return
        received = 0
        too_large = False

        async def limited_receive() -> Message:
            nonlocal received, too_large
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    too_large = True
                    raise BodyTooLarge
            return message

        try:
            await self.app(scope, limited_receive, send)
        except BodyTooLarge:
            await _plain(send, 413, "Soubor je příliš velký.")


class BodyTooLarge(Exception):
    pass


async def _plain(send: Send, status: int, text: str) -> None:
    body = text.encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"text/plain; charset=utf-8"),
                (b"content-length", str(len(body)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})
