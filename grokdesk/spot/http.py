"""Tiny HTTP layer with an injectable transport so tests never hit a network."""
from __future__ import annotations

import json
import socket
import urllib.error
import urllib.request
from typing import Callable

# transport(method, url, headers, body_bytes_or_None, timeout) -> (status, body_bytes)
Transport = Callable[[str, str, dict, "bytes | None", float], "tuple[int, bytes]"]


class TransportError(Exception):
    """The request may or may not have reached the server (timeout, reset...)."""


class HTTPStatusError(Exception):
    def __init__(self, status: int, body: bytes) -> None:
        super().__init__(f"HTTP {status}")
        self.status = status
        self.body = body[:500]


def urllib_transport(method, url, headers, body, timeout):
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, OSError) as exc:
        # Deliberately do not include the URL: it may carry an RPC key.
        raise TransportError(type(exc).__name__) from None


def request_json(transport: Transport, method: str, url: str, headers: dict,
                 payload=None, timeout: float = 10.0):
    body = None
    headers = dict(headers)
    if payload is not None:
        body = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    status, data = transport(method, url, headers, body, timeout)
    if not 200 <= status < 300:
        raise HTTPStatusError(status, data)
    try:
        return json.loads(data)
    except (ValueError, TypeError) as exc:
        raise HTTPStatusError(status, b"malformed JSON body") from exc
