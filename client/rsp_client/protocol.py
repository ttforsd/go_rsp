"""Wire protocol shared with the Go server.

Every frame is a JSON 2-element array ``[type, value]``.
"""

from __future__ import annotations

import base64
import json
import os
from typing import Any, Optional, Tuple
from urllib.parse import urlsplit, urlunsplit


def encode(kind: str, value: Any) -> str:
    return json.dumps([kind, value])


def decode(raw: str) -> Optional[Tuple[str, Any]]:
    """Return ``(type, value)`` or ``None`` for anything that isn't a valid frame."""
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, list) or len(data) < 2 or not isinstance(data[0], str):
        return None
    return data[0], data[1]


def normalize_server_url(raw: str) -> str:
    """Turn user input into a websocket URL ending at the relay endpoint.

    Accepts ``host``, ``host:port``, ``ws(s)://...`` or ``http(s)://...``.
    An empty path becomes ``/server``; any other path is preserved.
    """
    raw = (raw or "").strip()
    if not raw:
        raise ValueError("server address is empty")
    if "://" not in raw:
        raw = "ws://" + raw

    parts = urlsplit(raw)
    scheme = parts.scheme.lower()
    if scheme == "http":
        scheme = "ws"
    elif scheme == "https":
        scheme = "wss"
    elif scheme not in ("ws", "wss"):
        raise ValueError(f"unsupported URL scheme {parts.scheme!r}")

    if not parts.netloc:
        raise ValueError("server address has no host")

    path = parts.path
    if path in ("", "/"):
        path = "/server"
    return urlunsplit((scheme, parts.netloc, path, parts.query, parts.fragment))


def normalize_video_source(raw: str) -> str:
    """Return a URL as-is, or expand a local path to an absolute path."""
    raw = (raw or "").strip()
    if not raw:
        return ""
    if "://" in raw:
        return raw
    return os.path.abspath(os.path.expanduser(raw))


def basic_auth_header(user: str, password: str) -> str:
    token = base64.b64encode(f"{user}:{password}".encode("utf-8")).decode("ascii")
    return f"Basic {token}"


def format_time(seconds: Optional[float]) -> str:
    if seconds is None:
        return "--:--"
    total = max(0, int(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"
