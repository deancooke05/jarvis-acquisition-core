from __future__ import annotations

import html
import ipaddress
import re
import socket
from html.parser import HTMLParser
from urllib.parse import urlparse


class UnsafeURL(ValueError):
    pass


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def html_to_text(value: str, *, max_chars: int = 100_000) -> str:
    parser = _TextExtractor()
    parser.feed(value[: max_chars * 2])
    text = html.unescape(" ".join(parser.parts))
    return re.sub(r"\s+", " ", text).strip()[:max_chars]


def validate_public_url(url: str, *, resolve_dns: bool = False) -> str:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise UnsafeURL("Only HTTP(S) URLs are allowed")
    if parsed.username or parsed.password:
        raise UnsafeURL("Credentials in URLs are not allowed")
    if not parsed.hostname:
        raise UnsafeURL("URL hostname is required")
    hostname = parsed.hostname.rstrip(".").lower()
    if hostname in {"localhost", "localhost.localdomain"} or hostname.endswith(".local"):
        raise UnsafeURL("Local destinations are not allowed")
    try:
        addresses = [ipaddress.ip_address(hostname)]
    except ValueError:
        addresses = []
        if resolve_dns:
            try:
                addresses = [
                    ipaddress.ip_address(result[4][0])
                    for result in socket.getaddrinfo(hostname, parsed.port or 443)
                ]
            except socket.gaierror as exc:
                raise UnsafeURL("URL hostname could not be resolved") from exc
    for address in addresses:
        if not address.is_global:
            raise UnsafeURL("Private, loopback, reserved, and link-local destinations are denied")
    return url


_SECRET_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"(?i)(client[_-]?secret|bot[_-]?token|api[_-]?key)\s*[:=]\s*\S+"),
)


def redact_text(value: str) -> str:
    redacted = value
    for pattern in _SECRET_PATTERNS:
        redacted = pattern.sub("[REDACTED]", redacted)
    return redacted


def safe_untrusted_block(label: str, value: str, *, max_chars: int = 40_000) -> str:
    clean = value[:max_chars].replace("```", "` ` `")
    return f"<UNTRUSTED_{label}>\n{clean}\n</UNTRUSTED_{label}>"
