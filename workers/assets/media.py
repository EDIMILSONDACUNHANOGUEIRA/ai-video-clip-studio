"""Normalize optional external media locally, stripping metadata and video audio."""

import hashlib
import json
from pathlib import Path

import cv2
import numpy as np

from workers.assets.transport import AssetError
from workers.rendering.media import FFmpegRunner, MediaProbe
from workers.rendering.music import validate_music_label


def normalize_asset(content, candidate, workspace, settings, *, cancelled=lambda: False):
    kind = candidate["kind"]
    extension = {"image": ".png", "video": ".mp4", "sound": ".mp3"}[kind]
    local_wav = (
        kind == "sound"
        and candidate.get("provider") == "local"
        and content.startswith(b"RIFF")
        and content[8:12] == b"WAVE"
    )
    if local_wav:
        extension = ".wav"
    if kind == "sound":
        # Provider previews/generated output must be MP3, never a playlist or other demuxer.
        validate_music_label(
            "asset" + extension, "audio/wav" if local_wav else "audio/mpeg", content[:12]
        )
    source = Path(workspace) / ("remote" + extension)
    with source.open("xb") as stream:
        stream.write(content)
    runner = FFmpegRunner(
        settings.ffmpeg_path, settings.ffprobe_path, settings.asset_timeout_seconds
    )
    if cancelled():
        raise AssetError("ASSET_LEASE_LOST")
    destination = Path(workspace) / ("normalized.wav" if kind == "sound" else "normalized.mp4")
    if kind == "image":
        if not content.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")):
            raise AssetError("ASSET_MEDIA_INVALID")
        # Inspect dimensions before decompression; ffprobe has a bounded process budget.
        raw = runner._run(
            [
                runner.ffprobe_path,
                "-v",
                "error",
                "-protocol_whitelist",
                "file,pipe",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=width,height",
                "-of",
                "json",
                str(source),
            ],
            code="ASSET_MEDIA_INVALID",
            phase="verify",
        )
        dimensions = json.loads(raw)["streams"][0]
        if not all(
            type(dimensions.get(k)) is int and 16 <= dimensions[k] <= 4096
            for k in ("width", "height")
        ):
            raise AssetError("ASSET_MEDIA_INVALID")
        image = cv2.imdecode(np.frombuffer(content, dtype=np.uint8), cv2.IMREAD_COLOR)
        if image is None or image.shape[:2] != (dimensions["height"], dimensions["width"]):
            raise AssetError("ASSET_MEDIA_INVALID")
        # Do not forward encoded metadata, embedded profiles or ancillary chunks.
        cleaned = Path(workspace) / "clean.png"
        if not cv2.imwrite(str(cleaned), image):
            raise AssetError("ASSET_MEDIA_INVALID")
        source = cleaned
    if kind == "video":
        probe = MediaProbe(runner).inspect(source, max_duration_seconds=61)
        if probe["width"] > 1920 or probe["height"] > 1920:
            raise AssetError("ASSET_MEDIA_INVALID")
        runner.decode(
            source,
            video_stream_index=probe["video_stream_index"],
            audio_stream_index=probe["audio_stream_index"],
        )
    command = [
        runner.ffmpeg_path,
        "-v",
        "error",
        "-nostdin",
        "-n",
        "-protocol_whitelist",
        "file,pipe",
    ]
    if kind == "image":
        command += ["-loop", "1"]
    if kind == "sound":
        command += ["-f", "wav" if local_wav else "mp3"]
    command += ["-i", str(source)]
    if kind == "sound":
        command += [
            "-map",
            "0:a:0",
            "-vn",
            "-t",
            "2",
            "-ar",
            "48000",
            "-ac",
            "1",
            "-c:a",
            "pcm_s16le",
            "-f",
            "wav",
        ]
    else:
        command += [
            "-map",
            "0:v:0",
            "-an",
            "-t",
            "4",
            "-vf",
            "setpts=PTS-STARTPTS,scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1,fps=30",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "24",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            "-f",
            "mp4",
        ]
    command += ["-map_metadata", "-1", "-map_chapters", "-1", str(destination)]
    runner._run(command, code="ASSET_MEDIA_INVALID", phase="asset")
    if kind == "sound":
        from workers.rendering.music import inspect_music

        metadata = inspect_music(destination, runner)
        if not 10_000 <= metadata["duration_us"] <= 2_000_000:
            raise AssetError("ASSET_MEDIA_INVALID")
    else:
        metadata = MediaProbe(runner).inspect(destination, max_duration_seconds=5)
        if metadata["has_audio"] or metadata["width"] != 1080 or metadata["height"] != 1920:
            raise AssetError("ASSET_MEDIA_INVALID")
        runner.decode(destination, video_stream_index=metadata["video_stream_index"])
    return destination, {
        **{k: v for k, v in candidate.items() if k != "download_url"},
        "duration_us": metadata["duration_us"],
        "normalization": "asset-normalization-v1",
        "source_sha256": hashlib.sha256(content).hexdigest(),
        "authorization_declared": True,
    }
