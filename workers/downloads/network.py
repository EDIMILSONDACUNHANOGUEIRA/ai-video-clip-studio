"""Validate every target and connect to the validated IP, preventing DNS rebinding."""

import http.client
import io
import ipaddress
import socket
import ssl
from urllib.parse import urljoin, urlsplit

from yt_dlp.networking.common import RequestHandler, Response
from yt_dlp.networking.exceptions import HTTPError, TransportError


def public_target(url: str) -> tuple[str, str, tuple]:
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
        if (
            parsed.scheme != "https"
            or not host
            or parsed.username
            or parsed.password
            or parsed.port not in (None, 443)
            or "%" in host
        ):
            raise ValueError
        addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        if not addresses:
            raise ValueError
        for address in addresses:
            ip = ipaddress.ip_address(address[4][0])
            if not ip.is_global or (
                getattr(ip, "ipv4_mapped", None) is not None and not ip.ipv4_mapped.is_global
            ):
                raise ValueError
        return host, parsed.path or "/", addresses[0]
    except (ValueError, OSError):
        raise TransportError("NETWORK_TARGET_DENIED") from None


class PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, address, timeout):
        super().__init__(host, timeout=timeout, context=ssl.create_default_context())
        self.address = address

    def connect(self):
        family, socktype, protocol, _, sockaddr = self.address
        raw = socket.socket(family, socktype, protocol)
        raw.settimeout(self.timeout)
        try:
            raw.connect(sockaddr)  # No second hostname resolution.
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


class BoundedBody(io.RawIOBase):
    def __init__(self, response, connection, budget):
        self.response, self.connection, self.budget = response, connection, budget

    def readable(self):
        return True

    def read(self, size=None):
        # Unbounded reads are extractor metadata, not media streaming.
        maximum = 8 * 1024**2 if size is None or size < 0 else min(size, 1024**2)
        data = self.response.read(maximum + (1 if size is None or size < 0 else 0))
        if len(data) > maximum:
            raise TransportError("DOWNLOAD_TOO_LARGE")
        self.budget[0] -= len(data)
        if self.budget[0] < 0:
            raise TransportError("DOWNLOAD_TOO_LARGE")
        return data

    def close(self):
        self.response.close()
        self.connection.close()
        super().close()


class PublicHTTPSRH(RequestHandler):
    _SUPPORTED_URL_SCHEMES = ("https",)
    _SUPPORTED_PROXY_SCHEMES = ()
    budget_bytes = 2 * 1024**3

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.budget = [self.budget_bytes]

    def _check_extensions(self, extensions):
        super()._check_extensions(extensions)
        for name in ("timeout", "cookiejar", "keep_header_casing", "legacy_ssl"):
            extensions.pop(name, None)

    def _send(self, request):
        url, method, data = request.url, request.method, request.data
        for _ in range(6):
            host, path, address = public_target(url)
            parsed = urlsplit(url)
            if parsed.query:
                path += "?" + parsed.query
            connection = PinnedHTTPSConnection(
                host, address, min(self._calculate_timeout(request), 30)
            )
            try:
                headers = self._get_headers(request)
                for name in list(headers):
                    if name.lower() in {
                        "host",
                        "authorization",
                        "cookie",
                        "proxy-authorization",
                        "accept-encoding",
                    }:
                        del headers[name]
                headers["Accept-Encoding"] = "identity"
                connection.request(method, path, body=data, headers=headers)
                raw = connection.getresponse()
                if raw.status in {301, 302, 303, 307, 308}:
                    location = raw.getheader("Location")
                    raw.close()
                    connection.close()
                    if not location:
                        raise TransportError("DOWNLOAD_REDIRECT_DENIED")
                    url = urljoin(url, location)
                    if raw.status == 303 or (raw.status in {301, 302} and method == "POST"):
                        method, data = "GET", None
                    continue
                if raw.getheader("Content-Encoding", "identity").lower() not in {"identity", ""}:
                    raise TransportError("DOWNLOAD_ENCODING_DENIED")
                response = Response(
                    BoundedBody(raw, connection, self.budget),
                    url,
                    dict(raw.getheaders()),
                    status=raw.status,
                )
                if raw.status >= 400:
                    raise HTTPError(response)
                return response
            except HTTPError:
                raise
            except Exception as exc:
                connection.close()
                if isinstance(exc, TransportError):
                    raise
                raise TransportError("DOWNLOAD_NETWORK_ERROR") from None
        raise TransportError("DOWNLOAD_REDIRECT_DENIED")
