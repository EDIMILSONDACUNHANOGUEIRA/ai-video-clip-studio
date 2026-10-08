"""What a deployment mode requires (docs/CLOUD_MODE.md).

The same code serves both modes. "local" keeps today's single-operator installation. "cloud" serves
several accounts over the internet, so the API refuses to start unless object storage, HTTPS-only
cookies and origins, public host names and per-user storage keys are configured.
"""

LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]"}


def deployment_problems(settings) -> list[str]:
    """Stable codes for every cloud requirement the settings do not meet (empty in local mode)."""
    if settings.deployment_mode != "cloud":
        return []
    problems = []
    if settings.storage_backend != "s3":
        problems.append("CLOUD_REQUIRES_OBJECT_STORAGE")
    if not settings.cookie_secure:
        problems.append("CLOUD_REQUIRES_SECURE_COOKIES")
    if any(not origin.startswith("https://") for origin in settings.allowed_origins):
        problems.append("CLOUD_REQUIRES_HTTPS_ORIGINS")
    if set(settings.allowed_hosts) <= LOOPBACK_HOSTS:
        problems.append("CLOUD_REQUIRES_PUBLIC_HOSTS")
    if settings.key_layout != "user":
        problems.append("CLOUD_REQUIRES_USER_STORAGE_KEYS")
    # Account flows (docs/ACCOUNTS.md): people who register must confirm the address, so open
    # registration needs the mail worker; links must point to the public HTTPS site; registration
    # and password reset by email are protected by a CAPTCHA.
    if settings.registration_mode == "open" and not settings.email_enabled:
        problems.append("CLOUD_REQUIRES_EMAIL")
    if settings.email_enabled and not (settings.public_base_url or "").startswith("https://"):
        problems.append("CLOUD_REQUIRES_PUBLIC_BASE_URL")
    if (settings.registration_mode == "open" or settings.email_enabled) and not (
        settings.captcha_enabled and settings.turnstile_site_key
    ):
        problems.append("CLOUD_REQUIRES_CAPTCHA")
    return problems


class DeploymentError(RuntimeError):
    def __init__(self, problems: list[str]):
        super().__init__("CLOUD_CONFIGURATION_INVALID: " + ", ".join(problems))
        self.problems = problems


def require_valid_deployment(settings) -> None:
    problems = deployment_problems(settings)
    if problems:
        raise DeploymentError(problems)
