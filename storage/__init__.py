from storage.base import SignedRequest, StorageProvider, StoredObject
from storage.local import LocalStorageProvider
from storage.signing import UrlSigner

__all__ = ["LocalStorageProvider", "SignedRequest", "StoredObject", "StorageProvider", "UrlSigner", "create_storage"]


def create_storage(settings) -> StorageProvider:
    """The single composition point: local disk (default) or an S3-compatible bucket."""
    secret = getattr(settings, "session_secret", None)
    signer = UrlSigner(secret.get_secret_value()) if secret is not None else None
    if getattr(settings, "storage_backend", "local") == "s3":
        from storage.s3 import S3StorageProvider

        secret = settings.s3_secret_access_key
        key_id = settings.s3_access_key_id
        return S3StorageProvider(
            bucket=settings.s3_bucket, workspace_root=settings.storage_root, prefix=settings.s3_prefix,
            endpoint_url=settings.s3_endpoint_url, region=settings.s3_region,
            access_key_id=key_id.get_secret_value() if key_id else None,
            secret_access_key=secret.get_secret_value() if secret else None,
            path_style=settings.s3_path_style,
        )
    return LocalStorageProvider(settings.storage_root, signer)
