import io

import pytest

from backend.core.errors import DomainError
from storage import LocalStorageProvider


@pytest.mark.parametrize(
    "key", ["../outside", "/outside", "a/../outside", "a/./b", "a//b", "a\\b", "C:/file", ""]
)
def test_invalid_keys_are_rejected(tmp_path, key):
    store = LocalStorageProvider(tmp_path / "media")
    with pytest.raises(DomainError):
        store.resolve(key)


def test_immutable_objects_and_integrity(tmp_path):
    store = LocalStorageProvider(tmp_path / "media")
    result = store.put("source/fixture.mp4", io.BytesIO(b"fixture bytes"), 100)
    assert result.size == len(b"fixture bytes")
    assert len(result.checksum) == 64
    with pytest.raises(DomainError, match="OBJECT_EXISTS"):
        store.put("source/fixture.mp4", io.BytesIO(b"replacement"), 100)
    assert store.resolve(result.key).read_bytes() == b"fixture bytes"


def test_actual_stream_size_is_enforced(tmp_path):
    store = LocalStorageProvider(tmp_path / "media")
    with pytest.raises(DomainError, match="UPLOAD_TOO_LARGE"):
        store.put("source/fixture.mp4", io.BytesIO(b"x" * 11), 10)


def test_symlink_escape(tmp_path):
    store = LocalStorageProvider(tmp_path / "media")
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        (store.root / "link").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("Creating symlinks requires Windows developer mode")
    with pytest.raises(DomainError):
        store.resolve("link/secret")
