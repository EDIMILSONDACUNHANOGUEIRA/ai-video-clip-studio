from pathlib import Path

from backend.core.errors import DomainError

_MIME = {
    ".mp4": {"video/mp4"},
    ".mov": {"video/quicktime", "video/mp4"},
    ".webm": {"video/webm"},
}


def upload_extension(filename: str | None, content_type: str | None) -> str:
    """Name, extension and MIME checks that can run before the bytes exist."""
    if not filename or len(filename) > 180:
        raise DomainError("INVALID_FILENAME", "Nome de arquivo inválido.")
    if any(ord(c) < 32 or ord(c) == 127 or c in "/\\:" for c in filename):
        raise DomainError("INVALID_FILENAME", "Nome de arquivo inválido.")
    extension = Path(filename).suffix.lower()
    if extension not in _MIME:
        raise DomainError("UNSUPPORTED_VIDEO", "Use vídeo MP4, MOV ou WebM.", 415)
    mime = (content_type or "").split(";", 1)[0].strip().lower()
    if mime not in _MIME[extension]:
        raise DomainError("INVALID_MIME", "Tipo de mídia incompatível com a extensão.", 415)
    return extension


def validate_upload_label(filename: str | None, content_type: str | None, header: bytes) -> str:
    extension = upload_extension(filename, content_type)
    if extension in {".mp4", ".mov"}:
        valid = len(header) >= 12 and header[4:8] in {b"ftyp", b"moov", b"mdat", b"wide", b"free"}
    else:
        valid = header.startswith(b"\x1a\x45\xdf\xa3") and b"webm" in header[:4096]
    if not valid:
        raise DomainError(
            "INVALID_CONTAINER", "O arquivo não tem assinatura de vídeo permitida.", 415
        )
    return extension
