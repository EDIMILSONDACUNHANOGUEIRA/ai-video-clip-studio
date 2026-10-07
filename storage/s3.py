"""S3-compatible object storage (AWS S3, Cloudflare R2, Backblaze B2, MinIO).

Objects are write-once and carry their SHA-256 in metadata. Workers never get remote paths:
``materialize`` copies an object into the attempt workspace and verifies its hash. Attempt
workspaces and local caches live on the worker's disk (``workspace_root``).
"""

from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path
from typing import BinaryIO

from backend.core.errors import DomainError
from storage.base import SignedRequest, StorageProvider, StoredObject, validate_key
from storage.local import LocalStorageProvider

# Local-only areas keep working through resolve(): attempt workspaces and the semantic cache.
LOCAL_PREFIXES = ("attempts/", "sc/")
_MISSING = {"404", "NoSuchKey", "NotFound"}


class _Body:
    """File-like wrapper with ``with`` support around a botocore StreamingBody."""

    def __init__(self, body):
        self._body = body

    def read(self, size: int = -1) -> bytes:
        return self._body.read() if size is None or size < 0 else self._body.read(size)

    def close(self) -> None:
        self._body.close()

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()
        return False


class S3StorageProvider(StorageProvider):
    backend = "s3"

    def __init__(self, *, bucket: str, workspace_root: Path, prefix: str = "", client=None,
                 endpoint_url: str | None = None, region: str | None = None,
                 access_key_id: str | None = None, secret_access_key: str | None = None,
                 path_style: bool = False):
        if not bucket:
            raise ValueError("An S3 bucket is required")
        if prefix and (not prefix.endswith("/") or prefix.startswith("/")):
            raise ValueError("The S3 prefix must be relative and end with '/'")
        if client is None:
            import boto3
            from botocore.config import Config

            client = boto3.client(
                "s3", endpoint_url=endpoint_url, region_name=region,
                aws_access_key_id=access_key_id, aws_secret_access_key=secret_access_key,
                config=Config(signature_version="s3v4", retries={"max_attempts": 5, "mode": "standard"},
                              s3={"addressing_style": "path" if path_style else "auto"}),
            )
        self.client, self.bucket, self.prefix = client, bucket, prefix
        self.local = LocalStorageProvider(workspace_root)
        self.root = self.local.root

    def _key(self, key: str) -> str:
        return self.prefix + validate_key(key)

    @staticmethod
    def _missing(error) -> bool:
        response = getattr(error, "response", None) or {}
        return str(response.get("Error", {}).get("Code")) in _MISSING

    def _head(self, key: str) -> dict | None:
        from botocore.exceptions import ClientError

        try:
            return self.client.head_object(Bucket=self.bucket, Key=self._key(key))
        except ClientError as error:
            if self._missing(error):
                return None
            raise

    def resolve(self, key: str) -> Path:
        if key.startswith(LOCAL_PREFIXES):
            return self.local.resolve(key)
        raise DomainError("STORAGE_PATH_UNAVAILABLE", "Objetos remotos não têm caminho local; use materialize.", 409)

    def put(self, key: str, source: BinaryIO, max_bytes: int) -> StoredObject:
        if key.startswith(LOCAL_PREFIXES):
            return self.local.put(key, source, max_bytes)
        if self._head(key) is not None:
            raise DomainError("OBJECT_EXISTS", "O objeto já existe e foi preservado.", 409)
        digest, total = hashlib.sha256(), 0
        # Spool to disk first: the hash and the size limit are known before anything is sent.
        with tempfile.TemporaryFile(dir=self.root) as spool:
            while chunk := source.read(1024 * 1024):
                total += len(chunk)
                if total > max_bytes:
                    raise DomainError("UPLOAD_TOO_LARGE", "Vídeo excede o limite permitido.", 413)
                digest.update(chunk)
                spool.write(chunk)
            if total == 0:
                raise DomainError("EMPTY_UPLOAD", "Arquivo vazio.", 400)
            spool.seek(0)
            checksum = digest.hexdigest()
            self.client.upload_fileobj(spool, self.bucket, self._key(key),
                                       ExtraArgs={"Metadata": {"sha256": checksum}})
        return StoredObject(key=key, checksum=checksum, size=total)

    def open(self, key: str) -> BinaryIO:
        if key.startswith(LOCAL_PREFIXES):
            return self.local.open(key)
        from botocore.exceptions import ClientError

        try:
            response = self.client.get_object(Bucket=self.bucket, Key=self._key(key))
        except ClientError as error:
            if self._missing(error):
                raise FileNotFoundError(key) from None
            raise
        return _Body(response["Body"])

    def stat(self, key: str) -> StoredObject:
        if key.startswith(LOCAL_PREFIXES):
            return self.local.stat(key)
        digest, size = hashlib.sha256(), 0
        with self.open(key) as source:
            while chunk := source.read(1024 * 1024):
                digest.update(chunk)
                size += len(chunk)
        return StoredObject(key, digest.hexdigest(), size)

    def size(self, key: str) -> int | None:
        if key.startswith(LOCAL_PREFIXES):
            return self.local.size(key)
        head = self._head(key)
        return None if head is None else int(head["ContentLength"])

    def checksum_metadata(self, key: str) -> str | None:
        head = self._head(key)
        value = (head or {}).get("Metadata", {}).get("sha256")
        return value if isinstance(value, str) and len(value) == 64 else None

    def is_remote(self, key: str) -> bool:
        return not key.startswith(LOCAL_PREFIXES)

    def fingerprint(self, key: str) -> dict | None:
        head = self._head(key)
        if head is None:
            return None
        return {"etag": str(head.get("ETag", "")), "modified": str(head.get("LastModified", ""))}

    def delete(self, key: str) -> bool:
        if key.startswith(LOCAL_PREFIXES):
            return self.local.delete(key)
        if self._head(key) is None:
            return False
        self.client.delete_object(Bucket=self.bucket, Key=self._key(key))
        return True

    def materialize(self, key: str, into: Path | None = None) -> Path:
        if key.startswith(LOCAL_PREFIXES):
            return self.local.resolve(key)
        if into is None:
            raise DomainError("STORAGE_WORKSPACE_REQUIRED", "Objetos remotos exigem uma pasta de trabalho.", 409)
        validate_key(key)
        target = Path(into) / "objects" / hashlib.sha256(key.encode()).hexdigest()[:32] / Path(key).name
        if target.is_file():
            return target
        target.parent.mkdir(parents=True, exist_ok=True)
        expected = self.checksum_metadata(key)
        partial = target.with_name(target.name + ".part")
        digest = hashlib.sha256()
        try:
            with self.open(key) as source, partial.open("xb") as output:
                while chunk := source.read(1024 * 1024):
                    digest.update(chunk)
                    output.write(chunk)
            if expected is not None and digest.hexdigest() != expected:
                raise DomainError("STORAGE_INTEGRITY", "O objeto remoto não corresponde ao hash registrado.", 409)
            partial.replace(target)
        finally:
            partial.unlink(missing_ok=True)
        return target

    def attempt_directory(self, project_id: str, job_id: str, token: str) -> Path:
        return self.local.attempt_directory(project_id, job_id, token)

    def presign_upload(self, key: str, *, content_type: str, size: int, ttl: int, owner: str) -> SignedRequest:
        import time

        # ContentLength is signed: the store refuses a body of any other size.
        url = self.client.generate_presigned_url(
            "put_object", ExpiresIn=ttl, HttpMethod="PUT",
            Params={"Bucket": self.bucket, "Key": self._key(key), "ContentType": content_type,
                    "ContentLength": size},
        )
        return SignedRequest("PUT", url, int(time.time()) + ttl, {"Content-Type": content_type})

    def presign_download(self, key: str, *, filename: str, content_type: str, ttl: int, owner: str) -> SignedRequest:
        import time

        url = self.client.generate_presigned_url(
            "get_object", ExpiresIn=ttl,
            Params={"Bucket": self.bucket, "Key": self._key(key), "ResponseContentType": content_type,
                    "ResponseContentDisposition": f'attachment; filename="{filename}"'},
        )
        return SignedRequest("GET", url, int(time.time()) + ttl)
