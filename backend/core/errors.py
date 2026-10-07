# Operational failures do not establish that the uploaded source is corrupt.
OPERATIONAL_MEDIA_ERRORS = frozenset({"MEDIA_TIMEOUT", "JOB_TIMEOUT", "MEDIA_BINARY_UNAVAILABLE"})


class DomainError(Exception):
    """An intentional error with a public, content-free message."""

    def __init__(self, code: str, message: str, status_code: int = 400):
        super().__init__(code)
        self.code = code
        self.message = message
        self.status_code = status_code
