"""Opt-in HTTPS remote image fetcher with SSRF, size-cap, MIME, and magic-byte validation."""

from __future__ import annotations

import hashlib
import ipaddress
import socket
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable

from .policy import SandboxPolicy

ALLOWED_IMAGE_MIMES = frozenset(
    {
        "image/png",
        "image/jpeg",
        "image/jpg",
        "application/pdf",
        "application/octet-stream",
        "binary/octet-stream",
    }
)
_MAX_REDIRECTS = 5


class RemoteImageError(Exception):
    """Raised when an HTTPS image cannot be safely downloaded or verified."""


def sniff_image_ext(data: bytes) -> str | None:
    """Detect TeX-compatible image format strictly from file magic bytes."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"%PDF-"):
        return ".pdf"
    return None


def _validate_public_https_url(url: str) -> None:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme.lower() != "https":
        raise RemoteImageError(f"Only https:// URLs are permitted for remote images (got {parsed.scheme or 'none'}://).")
    host = parsed.hostname
    if not host:
        raise RemoteImageError("Remote image URL is missing a hostname.")

    try:
        infos = socket.getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise RemoteImageError(f"DNS lookup failed for '{host}': {exc}") from exc

    if not infos:
        raise RemoteImageError(f"No IP addresses resolved for '{host}'.")

    for _, _, _, _, sockaddr in infos:
        ip = ipaddress.ip_address(sockaddr[0])
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        ):
            raise RemoteImageError(f"Blocked non-public address '{ip}' for host '{host}'.")


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self, validate_fn: Callable[[str], None]) -> None:
        super().__init__()
        self._validate_fn = validate_fn
        self._count = 0

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self._count += 1
        if self._count > _MAX_REDIRECTS:
            raise RemoteImageError(f"Too many redirects (>{_MAX_REDIRECTS}).")
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        self._validate_fn(resolved)
        return super().redirect_request(req, fp, code, msg, headers, resolved)


def fetch_remote_image(url: str, policy: SandboxPolicy) -> tuple[str, bytes]:
    """Download and verify a single HTTPS image, returning ('_remote/<hash><ext>', bytes)."""
    if not policy.network_access:
        raise RemoteImageError("Remote image downloads are disabled by sandbox policy (network_access=False).")

    _validate_public_https_url(url)

    opener = urllib.request.build_opener(_SafeRedirectHandler(_validate_public_https_url))
    req = urllib.request.Request(url, headers={"User-Agent": "Litho/0.1 (+https://github.com/Litho-MD)"})

    try:
        with opener.open(req, timeout=policy.remote_timeout_sec) as resp:
            ctype = (resp.headers.get_content_type() or "").lower()
            if ctype and ctype not in ALLOWED_IMAGE_MIMES:
                raise RemoteImageError(f"Disallowed Content-Type '{ctype}' for remote image.")

            # Stream-read with strict byte cap so an untruthful/missing Content-Length cannot OOM
            limit = policy.max_remote_image_bytes
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > limit:
                    raise RemoteImageError(f"Remote image exceeds max size limit ({limit} bytes).")
                chunks.append(chunk)
            data = b"".join(chunks)
    except RemoteImageError:
        raise
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise RemoteImageError(f"Download failed: {exc}") from exc

    ext = sniff_image_ext(data)
    if ext is None:
        raise RemoteImageError("Downloaded payload is not a valid PNG, JPEG, or PDF image.")

    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
    return f"_remote/{digest}{ext}", data
