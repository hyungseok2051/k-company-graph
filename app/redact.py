"""Secret redaction.

Any string that may end up in a log line, an error detail, a delivery record or
an API response passes through :func:`redact` first. Two layers:

1. exact values of every configured secret (env),
2. patterns that look like a leaked key inside a URL or header dump.
"""

from __future__ import annotations

import logging
import re

from . import config

_PATTERNS = (
    # crtfc_key=... / serviceKey=... inside a URL or form body
    re.compile(r"(?i)((?:crtfc_key|serviceKey|service_key|api_?key)=)[^&\s\"']+"),
    re.compile(r"(?i)((?:authorization|x-api-key|x-admin-token|x-kcg-signature):\s*)\S+"),
    # a bare 40-char OpenDART key
    re.compile(r"\b[0-9a-f]{40}\b"),
    # 32+ char hex/base64-ish tokens
    re.compile(r"\b[A-Za-z0-9_\-]{43,}={0,2}\b"),
)

_MASK = "***"


def redact(text: object) -> str:
    """Return *text* with secrets and key-shaped tokens masked."""
    if text is None:
        return ""
    out = str(text)
    for secret in config.secret_values():
        if len(secret) >= 8:
            out = out.replace(secret, _MASK)
    for pattern in _PATTERNS:
        if pattern.groups:
            out = pattern.sub(lambda m, _p=pattern: m.group(1) + _MASK, out)
        else:
            out = pattern.sub(_MASK, out)
    return out


class RedactingFilter(logging.Filter):
    """Logging filter that masks secrets in the rendered message and args."""

    def filter(self, record: logging.LogRecord) -> bool:  # noqa: A003
        try:
            message = record.getMessage()
        except Exception:  # pragma: no cover - defensive
            return True
        cleaned = redact(message)
        if cleaned != message:
            record.msg = cleaned
            record.args = ()
        return True


def install_log_redaction() -> None:
    """Attach the redactor to the root logger handlers (idempotent)."""
    root = logging.getLogger()
    for handler in root.handlers:
        if not any(isinstance(f, RedactingFilter) for f in handler.filters):
            handler.addFilter(RedactingFilter())
    if not root.handlers:
        handler = logging.StreamHandler()
        handler.addFilter(RedactingFilter())
        root.addHandler(handler)
    root.setLevel(logging.INFO)
