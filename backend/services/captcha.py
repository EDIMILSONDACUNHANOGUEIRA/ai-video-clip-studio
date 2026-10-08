"""Cloudflare Turnstile on registration and password reset (docs/SECURITY.md).

The browser solves the challenge; the API confirms the answer with Cloudflare (one short request with
the secret, the answer and the browser's address) and checks that it was issued for this site and
for this action. Without an answer from Cloudflare the request is refused (fail closed).
"""

from __future__ import annotations

import ipaddress
import json
import urllib.parse
import urllib.request

from backend.core.errors import DomainError

VERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
# Cloudflare's documented test secrets answer for the host "example.com".
TEST_SECRETS = {"1x0000000000000000000000000000000AA", "2x0000000000000000000000000000000AA",
                "3x0000000000000000000000000000000AA"}
INVALID = ("CAPTCHA_INVALID", "Confirme que você não é um robô e tente novamente.", 400)
UNAVAILABLE = ("CAPTCHA_UNAVAILABLE", "Não foi possível verificar o desafio agora. Tente novamente.", 503)


class TurnstileVerifier:
    def __init__(self, settings, opener=None):
        self.settings = settings
        self.opener = opener or urllib.request.urlopen

    def _call(self, answer: str, remote_ip: str) -> dict:
        fields = {"secret": self.settings.turnstile_secret_key.get_secret_value(), "response": answer}
        try:
            fields["remoteip"] = str(ipaddress.ip_address(remote_ip))
        except ValueError:
            pass
        body = urllib.parse.urlencode(fields).encode("ascii")
        request = urllib.request.Request(VERIFY_URL, data=body, method="POST",
                                         headers={"Content-Type": "application/x-www-form-urlencoded"})
        with self.opener(request, timeout=self.settings.captcha_timeout_seconds) as response:
            return json.loads(response.read(65536))

    def require(self, answer: object, remote_ip: str, action: str) -> None:
        if not self.settings.captcha_enabled:
            return
        if not isinstance(answer, str) or not 1 <= len(answer) <= 2048:
            raise DomainError(*INVALID)
        try:
            result = self._call(answer, remote_ip)
        except Exception:  # noqa: BLE001 - network, TLS or JSON failure: refuse
            raise DomainError(*UNAVAILABLE) from None
        hosts = {host.lower() for host in self.settings.allowed_hosts}
        if not isinstance(result, dict) or result.get("success") is not True:
            raise DomainError(*INVALID)
        if result.get("action") not in (None, "", action):
            raise DomainError(*INVALID)
        hostname = str(result.get("hostname") or "").lower()
        testing = self.settings.turnstile_secret_key.get_secret_value() in TEST_SECRETS
        if hostname not in hosts and not (testing and hostname == "example.com"):
            raise DomainError(*INVALID)
