"""Bounded local WAV/MP3 validation shared by uploads and rendering."""

from pathlib import Path

from workers.rendering.media import (
    FFmpegRunner,
    MediaError,
    ProgressCallback,
    _microseconds,
    _positive_integer,
    _source,
    _stream_index,
)

MUSIC_MAX_BYTES = 100 * 1024**2
MUSIC_MAX_DURATION_US = 600_000_000
_MIMES = {".wav": {"audio/wav", "audio/x-wav", "audio/wave"}, ".mp3": {"audio/mpeg"}}


def _signature(extension: str, header: bytes) -> bool:
    if extension == ".wav":
        return len(header) >= 12 and header[:4] in {b"RIFF", b"RF64"} and header[8:12] == b"WAVE"
    if extension == ".mp3":
        return header.startswith(b"ID3") or (
            len(header) >= 4
            and header[0] == 0xFF
            and header[1] & 0xE0 == 0xE0
            and header[1] & 0x06 == 0x02  # Layer III only.
            and header[2] & 0xF0 not in {0, 0xF0}
            and header[2] & 0x0C != 0x0C
        )
    return False


def validate_music_label(filename: str | None, content_type: str | None, header: bytes) -> str:
    if (
        not filename
        or len(filename) > 180
        or any(ord(c) < 32 or ord(c) == 127 or c in "/\\:" for c in filename)
    ):
        raise MediaError("INVALID_FILENAME", "Nome de arquivo inválido.")
    extension = Path(filename).suffix.lower()
    if extension not in _MIMES:
        raise MediaError("UNSUPPORTED_MUSIC", "Use música WAV ou MP3.")
    mime = (content_type or "").split(";", 1)[0].strip().lower()
    if mime not in _MIMES[extension] or not _signature(extension, header):
        raise MediaError("INVALID_MUSIC", "A extensão, assinatura ou tipo de áudio é incompatível.")
    return extension


def inspect_music(
    path: Path,
    runner: FFmpegRunner,
    *,
    max_duration_us: int = MUSIC_MAX_DURATION_US,
    progress: ProgressCallback | None = None,
) -> dict:
    source = _source(path)
    if source.stat().st_size > MUSIC_MAX_BYTES:
        raise MediaError("MUSIC_SIZE_LIMIT", "A música excede o limite de 100 MiB.")
    with source.open("rb") as stream:
        header = stream.read(12)
    extension = source.suffix.lower()
    if not _signature(extension, header):
        raise MediaError("INVALID_MUSIC", "O arquivo não contém áudio WAV ou MP3 permitido.")
    data = runner.probe_json(source)
    format_data = data.get("format") or {}
    formats = set(str(format_data.get("format_name", "")).split(","))
    if (extension == ".wav" and "wav" not in formats) or (
        extension == ".mp3" and "mp3" not in formats
    ):
        raise MediaError("INVALID_MUSIC", "O container de áudio é incompatível.")
    audio = [s for s in data["streams"] if s.get("codec_type") == "audio"]
    if len(audio) != 1 or any(
        s.get("codec_type") not in {"audio", "video"}
        or (s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic"))
        for s in data["streams"]
    ):
        raise MediaError("INVALID_MUSIC", "A música precisa conter somente uma faixa de áudio.")
    stream = audio[0]
    codec = str(stream.get("codec_name", ""))
    if (extension == ".mp3" and codec != "mp3") or (
        extension == ".wav"
        and codec not in {"pcm_s16le", "pcm_s24le", "pcm_s32le", "pcm_f32le", "pcm_u8"}
    ):
        raise MediaError("INVALID_MUSIC", "O codec de áudio não é permitido.")
    rate = _positive_integer(stream.get("sample_rate"))
    channels = _positive_integer(stream.get("channels"))
    if not 8000 <= rate <= 192000 or channels not in {1, 2}:
        raise MediaError("INVALID_MUSIC", "Use áudio mono ou estéreo entre 8 e 192 kHz.")
    duration = _microseconds(stream.get("duration") or format_data.get("duration"), required=True)
    if duration is None or not 0 < duration <= max_duration_us:
        raise MediaError("MUSIC_DURATION_LIMIT", "A música deve ter duração de até dez minutos.")
    index = _stream_index(stream.get("index"))
    decoded_us = 0

    def decode_progress(event: dict) -> None:
        nonlocal decoded_us
        decoded_us = max(decoded_us, event.get("processed_us", 0))
        if progress is not None:
            progress(event)

    arguments = runner._input_command(source, decode_progress)
    arguments.extend(
        [
            "-xerror",
            "-map",
            f"0:{index}",
            "-vn",
            "-af",
            "asetpts=N/SR/TB",
            "-f",
            "null",
            "pipe:1",
        ]
    )
    runner._run(arguments, code="INVALID_MUSIC", phase="music_decode", progress=decode_progress)
    if decoded_us <= 0:
        raise MediaError("INVALID_MUSIC", "A duração do áudio decodificado é inválida.")
    if decoded_us > max_duration_us:
        raise MediaError("MUSIC_DURATION_LIMIT", "A música deve ter duração de até dez minutos.")
    if abs(decoded_us - duration) > 150_000:
        raise MediaError(
            "INVALID_MUSIC", "A duração declarada não corresponde ao áudio decodificado."
        )
    from workers.pacing.rhythm import inspect_rhythm

    rhythm = inspect_rhythm(source, runner, audio_stream_index=index, progress=progress)
    return {
        "duration_us": decoded_us,
        "audio_stream_index": index,
        "start_us": _microseconds(stream.get("start_time")) or 0,
        "codec": codec,
        "sample_rate": rate,
        "channels": channels,
        "format_name": str(format_data.get("format_name")),
        "rhythm": rhythm,
    }
