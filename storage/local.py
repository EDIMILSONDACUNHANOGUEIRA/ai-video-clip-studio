import hashlib
import re
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from typing import BinaryIO
from uuid import UUID

from backend.core.errors import DomainError
from storage.base import SignedRequest, StorageProvider, StoredObject
from storage.signing import UrlSigner

_KEY = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._/-]{0,500}$")


class ObjectWriter:
    """Incremental write-once file: size limit, SHA-256, and no partial file after abort."""

    def __init__(self, target: Path, key: str, max_bytes: int, expected_size: int | None):
        try:
            self._output = target.open("xb")
        except FileExistsError:
            raise DomainError("OBJECT_EXISTS", "O objeto já existe e foi preservado.", 409) from None
        self.target, self.key, self.max_bytes, self.expected = target, key, max_bytes, expected_size
        self._digest, self.total = hashlib.sha256(), 0

    def write(self, chunk: bytes) -> None:
        self.total += len(chunk)
        if self.total > self.max_bytes:
            raise DomainError("UPLOAD_TOO_LARGE", "Vídeo excede o limite permitido.", 413)
        self._digest.update(chunk)
        self._output.write(chunk)

    def commit(self) -> StoredObject:
        self._output.close()
        if self.total == 0:
            raise DomainError("EMPTY_UPLOAD", "Arquivo vazio.", 400)
        if self.expected is not None and self.total != self.expected:
            raise DomainError("UPLOAD_SIZE_MISMATCH", "O envio terminou com tamanho diferente do declarado.", 400)
        return StoredObject(key=self.key, checksum=self._digest.hexdigest(), size=self.total)

    def abort(self) -> None:
        self._output.close()
        self.target.unlink(missing_ok=True)


class LocalStorageProvider(StorageProvider):
    """Write-once objects. User-supplied names never form object keys."""

    backend = "local"

    def __init__(self, root: Path, signer: UrlSigner | None = None):
        root.mkdir(parents=True, exist_ok=True)
        self.root = root.resolve(strict=True)
        self.signer = signer

    def resolve(self, key: str) -> Path:
        pieces = PurePosixPath(key).parts
        if not _KEY.fullmatch(key) or any(p in {".", "..", ""} for p in key.split("/")):
            raise DomainError("INVALID_STORAGE_KEY", "Chave de armazenamento inválida.")
        if "\\" in key or key.startswith("/") or "//" in key:
            raise DomainError("INVALID_STORAGE_KEY", "Chave de armazenamento inválida.")
        raw = self.root.joinpath(*pieces)
        # Refuse symlinks/reparse points, including ones that point inside the root.
        current = self.root
        for piece in pieces:
            current = current / piece
            if current.is_symlink() or current.is_junction():
                raise DomainError("INVALID_STORAGE_KEY", "Destino de armazenamento inválido.")
        target = raw.resolve(strict=False)
        if not target.is_relative_to(self.root) or target == self.root:
            raise DomainError("INVALID_STORAGE_KEY", "Destino de armazenamento inválido.")
        return target

    def put(self, key: str, source: BinaryIO, max_bytes: int) -> StoredObject:
        return self.write_chunks(key, iter(lambda: source.read(1024 * 1024), b""), max_bytes)

    def write_chunks(
        self, key: str, chunks: Iterable[bytes], max_bytes: int, expected_size: int | None = None
    ) -> StoredObject:
        """Write-once streaming write with a size limit; a partial file never survives."""
        writer = self.writer(key, max_bytes, expected_size)
        try:
            for chunk in chunks:
                writer.write(chunk)
            return writer.commit()
        except BaseException:
            writer.abort()
            raise

    def writer(self, key: str, max_bytes: int, expected_size: int | None = None) -> "ObjectWriter":
        target = self.resolve(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        return ObjectWriter(self.resolve(key), key, max_bytes, expected_size)

    def open(self, key: str) -> BinaryIO:
        return self.resolve(key).open("rb")

    def stat(self, key: str) -> StoredObject:
        digest = hashlib.sha256()
        size = 0
        with self.open(key) as source:
            while chunk := source.read(1024 * 1024):
                digest.update(chunk)
                size += len(chunk)
        return StoredObject(key, digest.hexdigest(), size)

    def size(self, key: str) -> int | None:
        path = self.resolve(key)
        return path.stat().st_size if path.is_file() else None

    def delete(self, key: str) -> bool:
        path = self.resolve(key)
        if path.is_file() and not path.is_symlink():
            path.unlink()
            return True
        return False

    def materialize(self, key: str, into: Path | None = None) -> Path:
        # Local objects are already files: no copy, identical behavior to resolve().
        return self.resolve(key)

    @contextmanager
    def stage(self, key: str) -> Iterator[Path]:
        yield self.resolve(key)

    def attempt_directory(self, project_id: str, job_id: str, token: str) -> Path:
        # Ownership is persisted in PostgreSQL; a globally unique lease token
        # keeps new paths short enough for native FFmpeg on Windows.
        UUID(project_id)
        UUID(job_id)
        path = self.resolve(f"attempts/{UUID(token).hex}/workspace")
        path.mkdir(parents=True, exist_ok=False)
        return path

    def _signed(self, purpose: str, claims: dict, ttl: int) -> tuple[str, int]:
        if self.signer is None:
            raise DomainError("SIGNED_URL_UNAVAILABLE", "URLs assinadas indisponíveis.", 409)
        return self.signer.sign(purpose, claims, ttl)

    def presign_upload(self, key: str, *, content_type: str, size: int, ttl: int, owner: str) -> SignedRequest:
        self.resolve(key)
        token, expires = self._signed("upload", {"k": key, "n": size, "t": content_type, "u": owner}, ttl)
        return SignedRequest("PUT", f"/v1/storage/uploads/{token}", expires, {"Content-Type": content_type})

    def presign_download(self, key: str, *, filename: str, content_type: str, ttl: int, owner: str) -> SignedRequest:
        self.resolve(key)
        token, expires = self._signed("download", {"k": key, "f": filename, "t": content_type, "u": owner}, ttl)
        return SignedRequest("GET", f"/v1/storage/downloads/{token}", expires)
