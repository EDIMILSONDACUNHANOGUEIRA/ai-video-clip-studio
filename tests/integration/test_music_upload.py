"""Real bounded local music decoding and authenticated upload/download."""

import os
import subprocess
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from backend.api.main import create_app
from backend.models import Base
from workers.rendering.media import FFmpegRunner, MediaError
from workers.rendering.music import inspect_music

pytestmark = pytest.mark.real_media


@pytest.fixture
def music_runtime(media_paths):
    ffmpeg, ffprobe = media_paths
    if not os.environ.get("STUDIO_FFMPEG_PATH"):
        pytest.skip("Explicit local FFmpeg is required for real music tests.")
    return ffmpeg, ffprobe


def generate(ffmpeg, path, codec, channels=1, duration=1, sample_rate=48000):
    result = subprocess.run(
        [
            ffmpeg,
            "-hide_banner",
            "-v",
            "error",
            "-nostdin",
            "-n",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:sample_rate={sample_rate}:duration={duration}",
            "-ac",
            str(channels),
            "-c:a",
            codec,
            str(path),
        ],
        capture_output=True,
        timeout=30,
        shell=False,
    )
    assert result.returncode == 0, "Synthetic audio generation failed."


def _understate_mp3_frames(path: Path, frame_count: int) -> None:
    data = bytearray(path.read_bytes())
    marker = next((pos for tag in (b"Xing", b"Info") if (pos := data.find(tag)) >= 0), -1)
    assert marker >= 0, "Synthetic MP3 must include a Xing/Info frame count."
    flags = int.from_bytes(data[marker + 4 : marker + 8], "big")
    assert flags & 1, "Synthetic MP3 must declare its frame count."
    data[marker + 8 : marker + 12] = frame_count.to_bytes(4, "big")
    path.write_bytes(data)


@pytest.mark.parametrize(
    ("extension", "codec", "mime"),
    [(".wav", "pcm_s16le", "audio/wav"), (".mp3", "libmp3lame", "audio/mpeg")],
)
def test_real_music_upload_and_decode(
    settings, tmp_path, music_runtime, extension, codec, mime, inline_music_validation
):
    ffmpeg, ffprobe = music_runtime
    fixture = tmp_path / ("fictitious" + extension)
    generate(ffmpeg, fixture, codec)
    source = fixture.read_bytes()
    metadata = inspect_music(fixture, FFmpegRunner(ffmpeg, ffprobe, 30))
    assert 990_000 <= metadata["duration_us"] <= 1_100_000
    settings.max_upload_bytes = 2 * 1024**2
    settings.ffmpeg_path, settings.ffprobe_path = ffmpeg, ffprobe
    application = create_app(settings, publisher=lambda _: None)
    # Real ffprobe/decode through the worker's validation function, run in-process.
    application.state.music_validation = inline_music_validation(application)
    Base.metadata.create_all(application.state.engine)
    auth = {"Authorization": f"Bearer {settings.local_api_token.get_secret_value()}"}
    with TestClient(application) as client:
        project = client.post(
            "/v1/projects", headers=auth, json={"title": "Fictitious music test"}
        ).json()
        response = client.post(
            f"/v1/projects/{project['id']}/music-assets",
            headers=auth,
            files={"file": (fixture.name, source, mime)},
            data={"authorized": "true"},
        )
        assert response.status_code == 201
        asset = response.json()
        assert asset["status"] == "READY" and asset["bytes"] == len(source)
        assert client.get(asset["content_url"], headers=auth).content == source
        assert (
            client.get(asset["content_url"], headers=auth | {"Range": "bytes=0-31"}).status_code
            == 206
        )
    assert fixture.read_bytes() == source


def test_decode_rejects_corrupt_container_and_unsupported_channels(tmp_path, music_runtime):
    ffmpeg, ffprobe = music_runtime
    corrupt = tmp_path / "corrupt.wav"
    corrupt.write_bytes(b"RIFF" + b"\0" * 4 + b"WAVE" + b"broken")
    with pytest.raises(MediaError):
        inspect_music(corrupt, FFmpegRunner(ffmpeg, ffprobe, 30))
    multichannel = tmp_path / "four.wav"
    generate(ffmpeg, multichannel, "pcm_s16le", channels=4)
    with pytest.raises(MediaError, match="mono ou estéreo"):
        inspect_music(multichannel, FFmpegRunner(ffmpeg, ffprobe, 30))


def test_music_rejects_understated_mp3_duration(tmp_path, music_runtime):
    ffmpeg, ffprobe = music_runtime
    fixture = tmp_path / "fictitious-two-seconds.mp3"
    generate(ffmpeg, fixture, "libmp3lame", duration=2)
    runner = FFmpegRunner(ffmpeg, ffprobe, 30)
    original = inspect_music(fixture, runner)
    assert 1_900_000 <= original["duration_us"] <= 2_100_000

    forged = tmp_path / "fictitious-understated.mp3"
    forged.write_bytes(fixture.read_bytes())
    _understate_mp3_frames(forged, 18)
    reported = runner.probe_json(forged)
    assert float(reported["format"]["duration"]) < 1
    with pytest.raises(MediaError) as caught:
        inspect_music(forged, runner)
    assert caught.value.code == "INVALID_MUSIC"
    with pytest.raises(MediaError) as caught:
        inspect_music(forged, runner, max_duration_us=1_000_000)
    assert caught.value.code == "MUSIC_DURATION_LIMIT"


def test_music_rejects_decoded_audio_beyond_ten_minutes(tmp_path, music_runtime):
    ffmpeg, ffprobe = music_runtime
    forged = tmp_path / "fictitious-long-understated.mp3"
    generate(ffmpeg, forged, "libmp3lame", duration=601, sample_rate=8000)
    _understate_mp3_frames(forged, 18)
    runner = FFmpegRunner(ffmpeg, ffprobe, 30)
    assert float(runner.probe_json(forged)["format"]["duration"]) < 600
    with pytest.raises(MediaError) as caught:
        inspect_music(forged, runner)
    assert caught.value.code == "MUSIC_DURATION_LIMIT"


def test_music_migration_preserves_existing_revision(tmp_path):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, text

    root = Path(__file__).resolve().parents[2]
    engine = create_engine(f"sqlite:///{tmp_path / 'migration.db'}")
    with engine.begin() as connection:
        config = Config(str(root / "alembic.ini"))
        config.attributes["connection"] = connection
        command.upgrade(config, "0002_editorial")
        owner, project, video, job, candidate, clip, revision = [uuid4().hex for _ in range(7)]
        # Only fictitious rows in this fresh, local migration fixture.
        connection.execute(
            text("INSERT INTO users (id,local_code) VALUES (:id,'migration-fixture')"),
            {"id": owner},
        )
        connection.execute(
            text(
                "INSERT INTO projects (id,user_id,title,platform,duration_preset,style,config) VALUES (:id,:owner,'fixture','shorts','auto','podcast','{}')"
            ),
            {"id": project, "owner": owner},
        )
        connection.execute(
            text(
                "INSERT INTO videos (id,project_id,storage_key,checksum,bytes,mime_type,original_name,status,duration_us,media_metadata) VALUES (:id,:project,'fixture.mp4',:hash,1,'video/mp4','fixture.mp4','READY',2000000,'{}')"
            ),
            {"id": video, "project": project, "hash": "a" * 64},
        )
        connection.execute(
            text(
                "INSERT INTO processing_jobs (id,project_id,video_id,owner_id,idempotency_route,idempotency_key,payload_hash,status,stage,progress,attempts,event_sequence) VALUES (:id,:project,:video,:owner,'fixture','fixture',:hash,'COMPLETED','DONE',100,1,1)"
            ),
            {"id": job, "project": project, "video": video, "owner": owner, "hash": "b" * 64},
        )
        connection.execute(
            text(
                "INSERT INTO clip_candidates (id,job_id,video_id,start_us,end_us,text,score,coverage,explanation) VALUES (:id,:job,:video,0,2000000,'fixture',70,1,'{}')"
            ),
            {"id": candidate, "job": job, "video": video},
        )
        connection.execute(
            text(
                "INSERT INTO clips (id,project_id,video_id,job_id,candidate_id,current_revision,created_at) VALUES (:id,:project,:video,:job,:candidate,1,CURRENT_TIMESTAMP)"
            ),
            {"id": clip, "project": project, "video": video, "job": job, "candidate": candidate},
        )
        connection.execute(
            text(
                "INSERT INTO clip_revisions (id,clip_id,revision,document,created_at) VALUES (:id,:clip,1,:document,CURRENT_TIMESTAMP)"
            ),
            {"id": revision, "clip": clip, "document": '{"start_us":0,"end_us":2000000}'},
        )
        before = connection.execute(text("SELECT * FROM clip_revisions")).all()
        command.upgrade(config, "head")
        assert connection.execute(text("SELECT * FROM clip_revisions")).all() == before
        assert connection.execute(text("SELECT count(*) FROM music_assets")).scalar_one() == 0
    engine.dispose()
