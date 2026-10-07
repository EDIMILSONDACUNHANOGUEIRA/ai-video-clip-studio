"""Object storage contract. Local paths are materialized caches, not remote keys."""

import re
import shutil
import tempfile
from abc import ABC, abstractmethod
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO

from backend.core.errors import DomainError

KEY_PATTERN = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._/-]{0,500}$")


def validate_key(key: str) -> str:
    """Server-generated keys only: no traversal, absolute paths or empty segments."""
    if (
        not isinstance(key, str)
        or not KEY_PATTERN.fullmatch(key)
        or any(part in {".", "..", ""} for part in key.split("/"))
        or "\\" in key
    ):
        raise DomainError("INVALID_STORAGE_KEY", "Chave de armazenamento inválida.")
    return key


@dataclass(frozen=True)
class StoredObject:
    key: str
    checksum: str
    size: int


@dataclass(frozen=True)
class SignedRequest:
    """A request the browser performs itself; ``url`` is absolute (cloud) or ``/v1/...`` (local API)."""

    method: str
    url: str
    expires_at: int
    headers: dict[str, str] = field(default_factory=dict)


class StorageProvider(ABC):
    """Immutable objects; cloud adapters verify SHA-256 when objects are materialized.

    ``resolve`` returns a local path and only exists for local objects and attempt workspaces.
    Code that needs a file for FFmpeg or a model uses ``materialize``/``stage`` instead, which
    is a no-copy operation for local storage. No adapter may overwrite an existing object or
    trust a user-supplied filename.
    """

    backend = "abstract"

    @abstractmethod
    def resolve(self, key: str) -> Path: ...

    @abstractmethod
    def put(self, key: str, source: BinaryIO, max_bytes: int) -> StoredObject: ...

    @abstractmethod
    def open(self, key: str) -> BinaryIO: ...

    @abstractmethod
    def stat(self, key: str) -> StoredObject: ...

    @abstractmethod
    def attempt_directory(self, project_id: str, job_id: str, token: str) -> Path: ...

    def copy_from(self, key: str, path: Path, max_bytes: int) -> StoredObject:
        with path.open("rb") as source:
            return self.put(key, source, max_bytes)

    def exists(self, key: str) -> bool:
        return self.size(key) is not None

    def size(self, key: str) -> int | None:
        raise NotImplementedError

    def delete(self, key: str) -> bool:
        raise NotImplementedError

    def is_remote(self, key: str) -> bool:
        """True when ``key`` lives in object storage (no local path, no inode)."""
        return False

    def fingerprint(self, key: str) -> dict | None:
        """Cheap change detector for remote objects (ETag + modification time)."""
        return None

    def materialize(self, key: str, into: Path | None = None) -> Path:
        """A readable local file for ``key``; remote objects are copied into ``into``."""
        raise NotImplementedError

    @contextmanager
    def stage(self, key: str) -> Iterator[Path]:
        """Temporary local copy (removed afterwards) for callers without a job workspace."""
        directory = Path(tempfile.mkdtemp(prefix="studio-stage-"))
        try:
            yield self.materialize(key, directory)
        finally:
            shutil.rmtree(directory, ignore_errors=True)

    def presign_upload(self, key: str, *, content_type: str, size: int, ttl: int, owner: str) -> SignedRequest:
        raise DomainError("SIGNED_URL_UNAVAILABLE", "URLs assinadas indisponíveis neste armazenamento.", 409)

    def presign_download(self, key: str, *, filename: str, content_type: str, ttl: int, owner: str) -> SignedRequest:
        raise DomainError("SIGNED_URL_UNAVAILABLE", "URLs assinadas indisponíveis neste armazenamento.", 409)
