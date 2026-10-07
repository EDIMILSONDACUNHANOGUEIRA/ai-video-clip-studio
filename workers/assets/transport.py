"""Pinned HTTPS, exact host allowlists, bounded responses and no credential redirects."""

import json
import time
from urllib.parse import urljoin, urlsplit

from workers.downloads.network import PinnedHTTPSConnection, public_target


class AssetError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


HOSTS = {
    "pexels": {"api": {"api.pexels.com"}, "media": {"images.pexels.com", "videos.pexels.com"}},
    "freesound": {"api": {"freesound.org"}, "media": {"cdn.freesound.org"}},
    "elevenlabs": {"api": {"api.elevenlabs.io"}, "media": set()},
}


def allowed_url(url, provider, purpose):
    try:
        value = urlsplit(url)
        return (
            isinstance(url, str)
            and len(url) <= 2048
            and value.scheme == "https"
            and value.port in {None, 443}
            and not value.username
            and not value.password
            and not value.fragment
            and value.hostname in HOSTS[provider][purpose]
        )
    except (ValueError, TypeError, KeyError):
        return False


class AssetHTTP:
    def __init__(self, *, timeout=15, cancelled=lambda: False):
        self.timeout, self.cancelled = timeout, cancelled

    def request(
        self, url, *, provider, purpose="api", headers=None, body=None, max_bytes=1_048_576
    ):
        deadline = time.monotonic() + self.timeout
        for redirect in range(4):
            if not allowed_url(url, provider, purpose):
                raise AssetError("ASSET_DESTINATION_DENIED")
            connection = None
            try:
                host, path, address = public_target(url)
                if urlsplit(url).query:
                    path += "?" + urlsplit(url).query
                connection = PinnedHTTPSConnection(host, address, timeout=self.timeout)
                connection.request(
                    "POST" if body is not None else "GET",
                    path,
                    body=body,
                    headers={"Accept-Encoding": "identity", **(headers or {})},
                )
                response = connection.getresponse()
                if 300 <= response.status < 400:
                    # API keys and charged POSTs are never replayed at another location.
                    if purpose != "media" or body is not None or redirect == 3:
                        raise AssetError("ASSET_REDIRECT_DENIED")
                    url = urljoin(url, response.getheader("Location", ""))
                    headers = None
                    continue
                if response.status == 429:
                    raise AssetError("ASSET_RATE_LIMIT")
                if response.status != 200:
                    raise AssetError("ASSET_PROVIDER_FAILED")
                length = response.getheader("Content-Length")
                if (length and int(length) > max_bytes) or response.getheader(
                    "Content-Encoding"
                ) not in {None, "identity"}:
                    raise AssetError("ASSET_TOO_LARGE")
                chunks, size = [], 0
                while True:
                    if self.cancelled() or time.monotonic() >= deadline:
                        raise AssetError("ASSET_TIMEOUT")
                    if connection.sock:
                        connection.sock.settimeout(max(0.01, deadline - time.monotonic()))
                    chunk = response.read(min(65536, max_bytes + 1 - size))
                    if not chunk:
                        return b"".join(chunks)
                    chunks.append(chunk)
                    size += len(chunk)
                    if size > max_bytes:
                        raise AssetError("ASSET_TOO_LARGE")
            except AssetError:
                raise
            except Exception:
                raise AssetError("ASSET_NETWORK_FAILED") from None
            finally:
                if connection:
                    connection.close()
        raise AssetError("ASSET_REDIRECT_DENIED")

    def json(self, url, **kwargs):
        try:
            value = json.loads(self.request(url, **kwargs))
            if not isinstance(value, dict):
                raise ValueError
            return value
        except (ValueError, TypeError):
            raise AssetError("ASSET_RESPONSE_INVALID") from None
