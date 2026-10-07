from __future__ import annotations

import copy
import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, Mock

import pytest

from workers.rendering.media import FFmpegRunner, MediaAbort, MediaError, MediaPipeline, MediaProbe


@pytest.fixture
def mp4(tmp_path):
    source = tmp_path / "source.mp4"
    source.write_bytes(b"\x00\x00\x00\x18ftypisom" + bytes(64))
    return source


@pytest.fixture
def probe_data():
    return {
        "format": {
            "format_name": "mov,mp4,m4a,3gp,3g2,mj2",
            "duration": "2.500000",
            "start_time": "-0.050000",
        },
        "streams": [
            {
                "index": 0,
                "codec_type": "video",
                "codec_name": "h264",
                "width": 320,
                "height": 180,
                "duration": "2.500000",
                "start_time": "-0.050000",
                "time_base": "1/12288",
                "sample_aspect_ratio": "1:1",
            },
            {
                "index": 1,
                "codec_type": "audio",
                "codec_name": "aac",
                "start_time": "0.200000",
                "sample_rate": "48000",
            },
        ],
    }


def make_probe(data):
    runner = Mock(spec=FFmpegRunner)
    runner.probe_json.return_value = data
    return MediaProbe(runner)


def test_probe_uses_integer_microseconds_and_relative_audio_origin(mp4, probe_data):
    metadata = make_probe(probe_data).inspect(mp4)
    assert metadata["duration_us"] == 2_500_000
    assert metadata["canonical_origin_us"] == -50_000
    assert metadata["audio_origin_us"] == 250_000
    assert metadata["has_audio"] is True
    json.dumps(metadata, allow_nan=False)


def test_video_without_audio_is_supported(mp4, probe_data):
    probe_data["streams"] = probe_data["streams"][:1]
    metadata = make_probe(probe_data).inspect(mp4)
    assert metadata["has_audio"] is False
    assert metadata["audio_origin_us"] is None


def test_missing_stream_time_is_explicitly_estimated(mp4, probe_data):
    probe_data["streams"][0].pop("start_time")
    probe_data["streams"][1].pop("start_time")
    metadata = make_probe(probe_data).inspect(mp4)
    assert metadata["canonical_origin_estimated"] is True
    assert metadata["audio_origin_us"] is None


def test_probe_selects_real_video_index_instead_of_earlier_attached_cover(mp4, probe_data):
    main = {**probe_data["streams"][0], "index": 3}
    audio = {**probe_data["streams"][1], "index": 5}
    cover = {
        "index": 0,
        "codec_type": "video",
        "codec_name": "mjpeg",
        "width": 160,
        "height": 90,
        "disposition": {"attached_pic": 1},
    }
    probe_data["streams"] = [cover, audio, main]
    metadata = make_probe(probe_data).inspect(mp4)
    assert metadata["video_stream_index"] == 3
    assert metadata["audio_stream_index"] == 5
    assert (metadata["width"], metadata["height"]) == (320, 180)


@pytest.mark.parametrize(
    "field,value,code",
    [
        ("duration", "nan", "media_timing_invalid"),
        ("duration", "inf", "media_timing_invalid"),
        ("duration", "-1", "media_duration_invalid"),
        ("duration", "0", "media_duration_invalid"),
        ("duration", "7201", "media_duration_limit"),
        ("width", 3841, "media_resolution_limit"),
        ("height", 3841, "media_resolution_limit"),
        ("width", True, "media_dimensions_invalid"),
        ("sample_aspect_ratio", "100:1", "media_aspect_limit"),
        ("sample_aspect_ratio", "1:0", "media_aspect_limit"),
        ("index", -1, "media_stream_invalid"),
        ("index", True, "media_stream_invalid"),
    ],
)
def test_probe_rejects_invalid_metadata_and_resource_excess(mp4, probe_data, field, value, code):
    probe_data["streams"][0][field] = value
    with pytest.raises(MediaError) as error:
        make_probe(probe_data).inspect(mp4)
    assert error.value.code == code


def test_nonfinite_format_duration_is_not_hidden_by_valid_stream(mp4, probe_data):
    probe_data["format"]["duration"] = "nan"
    with pytest.raises(MediaError, match="tempos inválidos"):
        make_probe(probe_data).inspect(mp4)


def test_4k_portrait_dimensions_are_allowed(mp4, probe_data):
    probe_data["streams"][0].update(width=2160, height=3840)
    metadata = make_probe(probe_data).inspect(mp4)
    assert (metadata["width"], metadata["height"]) == (2160, 3840)


def test_unknown_video_codec_is_rejected(mp4, probe_data):
    probe_data["streams"][0]["codec_name"] = "unknown"
    with pytest.raises(MediaError) as error:
        make_probe(probe_data).inspect(mp4)
    assert error.value.code == "media_video_missing"


def test_corrupt_signature_is_rejected_before_probe(tmp_path, probe_data):
    source = tmp_path / "corrupt.mp4"
    source.write_bytes(b"<!DOCTYPE html>" + bytes(100))
    probe = make_probe(probe_data)
    with pytest.raises(MediaError) as error:
        probe.inspect(source)
    assert error.value.code == "media_signature_invalid"
    probe.runner.probe_json.assert_not_called()


def test_container_must_match_signature(mp4, probe_data):
    probe_data["format"]["format_name"] = "mpegts"
    with pytest.raises(MediaError) as error:
        make_probe(probe_data).inspect(mp4)
    assert error.value.code == "media_container_mismatch"


def test_webm_requires_doc_type_not_just_ebml(tmp_path, probe_data):
    source = tmp_path / "fake.webm"
    source.write_bytes(b"\x1a\x45\xdf\xa3\x42\x82\x88matroska" + bytes(30))
    with pytest.raises(MediaError) as error:
        make_probe(probe_data).inspect(source)
    assert error.value.code == "media_signature_invalid"


def test_audio_and_proxy_commands_use_absolute_local_paths_and_no_overwrite(mp4, tmp_path):
    runner = FFmpegRunner()
    runner._run = Mock(return_value=b"")
    runner.audio(mp4, tmp_path / "audio.wav")
    runner.proxy(mp4, tmp_path / "proxy.mp4")
    for call in runner._run.call_args_list:
        arguments = call.args[0]
        assert "-n" in arguments and "-y" not in arguments
        assert arguments[arguments.index("-protocol_whitelist") + 1] == "file,pipe"
        assert Path(arguments[arguments.index("-i") + 1]).is_absolute()
        assert Path(arguments[-1]).is_absolute()
        assert "-nostdin" in arguments
    proxy_command = runner._run.call_args_list[1].args[0]
    assert "-copyts" in proxy_command and "-start_at_zero" in proxy_command
    assert (
        proxy_command[proxy_command.index("-map", proxy_command.index("-map") + 1) + 1] == "0:a:0?"
    )


def test_existing_destination_and_source_are_preserved(mp4, tmp_path):
    destination = tmp_path / "proxy.mp4"
    destination.write_bytes(b"preserved output")
    original = mp4.read_bytes()
    runner = FFmpegRunner()
    runner._run = Mock()
    for output in [destination, mp4]:
        with pytest.raises(MediaError) as error:
            runner.proxy(mp4, output)
        assert error.value.code == "media_output_exists"
    runner._run.assert_not_called()
    assert mp4.read_bytes() == original
    assert destination.read_bytes() == b"preserved output"


def test_absolute_stream_indices_are_used_for_audio_proxy_and_decode(mp4, tmp_path):
    runner = FFmpegRunner()
    runner._run = Mock(return_value=b"")
    runner.audio(mp4, tmp_path / "audio.wav", audio_stream_index=5)
    runner.proxy(mp4, tmp_path / "proxy.mp4", video_stream_index=3, audio_stream_index=5)
    runner.decode(mp4, video_stream_index=3, audio_stream_index=5)
    commands = [call.args[0] for call in runner._run.call_args_list]
    mappings = [
        [arguments[i + 1] for i, value in enumerate(arguments) if value == "-map"]
        for arguments in commands
    ]
    assert mappings == [["0:5"], ["0:3", "0:5"], ["0:3", "0:5"]]


@pytest.mark.parametrize("index", [-1, True, "0:v:0", 1024])
def test_untrusted_stream_index_cannot_become_a_map_argument(mp4, tmp_path, index):
    runner = FFmpegRunner()
    runner._run = Mock()
    with pytest.raises(MediaError) as error:
        runner.proxy(mp4, tmp_path / "proxy.mp4", video_stream_index=index)
    assert error.value.code == "media_stream_invalid"
    runner._run.assert_not_called()


def test_remote_url_cannot_be_used_as_input(tmp_path):
    runner = FFmpegRunner()
    runner._run = Mock()
    with pytest.raises(MediaError) as error:
        runner.proxy(Path("https://example.test/private.mp4"), tmp_path / "proxy.mp4")
    assert error.value.code == "media_source_missing"
    runner._run.assert_not_called()


def test_corrupt_probe_json_is_sanitized(mp4):
    runner = FFmpegRunner()
    runner._run = Mock(return_value=b"private malformed media content")
    with pytest.raises(MediaError) as error:
        runner.probe_json(mp4)
    assert error.value.code == "media_probe_invalid"
    assert "private" not in str(error.value)


@pytest.mark.parametrize("data", [{"streams": ["invalid"]}, {"streams": [], "format": []}])
def test_malformed_probe_shapes_are_sanitized(mp4, data):
    runner = FFmpegRunner()
    runner._run = Mock(return_value=json.dumps(data).encode())
    with pytest.raises(MediaError) as error:
        runner.probe_json(mp4)
    assert error.value.code == "media_probe_invalid"


def test_process_failure_does_not_disclose_stderr_or_source_name():
    runner = FFmpegRunner(timeout_seconds=10)
    with pytest.raises(MediaError) as error:
        runner._run(
            [
                sys.executable,
                "-c",
                "import sys;sys.stderr.write('PRIVATE_TOKEN_'*10000);sys.exit(9)",
            ],
            code="media_decode_failed",
            phase="decode",
        )
    assert error.value.code == "media_decode_failed"
    assert "PRIVATE_TOKEN" not in str(error.value)


def test_timeout_terminates_owned_process_and_returns_sanitized_error():
    runner = FFmpegRunner(timeout_seconds=0.15)
    with pytest.raises(MediaError) as error:
        runner._run(
            [sys.executable, "-c", "import time;time.sleep(10)"],
            code="media_decode_failed",
            phase="decode",
        )
    assert error.value.code == "media_timeout"


def test_total_budget_prevents_later_command_after_deadline(monkeypatch):
    import workers.rendering.media as media

    runner = FFmpegRunner(timeout_seconds=1)
    monotonic = Mock(side_effect=[10.0, 10.5, 11.1])
    monkeypatch.setattr(media.time, "monotonic", monotonic)
    popen = Mock()
    monkeypatch.setattr(subprocess, "Popen", popen)
    with runner.total_budget():
        assert runner._remaining_timeout() == 0.5
        with pytest.raises(MediaError) as error:
            runner._run(["ffmpeg"], code="media_proxy_failed", phase="proxy")
    assert error.value.code == "media_timeout"
    popen.assert_not_called()
    assert runner.total_deadline is None


def test_termination_targets_owned_pid_tree_or_posix_group(monkeypatch):
    import os
    import signal

    import workers.rendering.media as media

    process = Mock(pid=54321)
    process.poll.return_value = None
    if os.name == "nt":
        run = Mock()
        monkeypatch.setattr(subprocess, "run", run)
        media._terminate_group(process)
        arguments = run.call_args.args[0]
        assert arguments[1:] == ["/PID", "54321", "/T", "/F"]
        assert "/IM" not in arguments
        assert run.call_args.kwargs["shell"] is False
    else:
        killpg = Mock()
        monkeypatch.setattr(os, "killpg", killpg)
        media._terminate_group(process)
        killpg.assert_called_once_with(54321, signal.SIGKILL)


def test_popen_never_uses_shell_and_starts_own_process_group(monkeypatch):
    import io
    import os

    process = Mock(stdout=io.BytesIO(b"{}"), stderr=io.BytesIO(b""), returncode=0)
    popen = Mock(return_value=process)
    monkeypatch.setattr(subprocess, "Popen", popen)
    FFmpegRunner()._run(["trusted-binary", "-argument"], code="media_decode_failed", phase="decode")
    kwargs = popen.call_args.kwargs
    assert kwargs["shell"] is False
    assert kwargs["stdin"] == subprocess.DEVNULL
    assert (
        kwargs.get("start_new_session") is True
        if os.name != "nt"
        else kwargs["creationflags"] == subprocess.CREATE_NEW_PROCESS_GROUP
    )


def test_progress_reports_only_machine_timing_and_phase():
    events = []
    command = "import sys;sys.stdout.write('out_time_us=1500000\\nprogress=end\\n');sys.stderr.write('PRIVATE CONTENT')"
    FFmpegRunner()._run(
        [sys.executable, "-c", command],
        code="media_decode_failed",
        phase="proxy",
        progress=events.append,
    )
    assert events == [
        {"phase": "proxy", "processed_us": 1_500_000},
        {"phase": "proxy", "complete": True},
    ]


def test_explicit_progress_abort_terminates_process_and_reaches_caller():
    command = "import sys,time;print('out_time_us=100',flush=True);time.sleep(10)"

    def abort(event):
        raise MediaAbort("LEASE_LOST", "A tentativa perdeu a autorização de execução.")

    with pytest.raises(MediaAbort) as error:
        FFmpegRunner(timeout_seconds=3)._run(
            [sys.executable, "-c", command],
            code="media_decode_failed",
            phase="proxy",
            progress=abort,
        )
    assert error.value.code == "LEASE_LOST"


def test_informational_progress_failure_does_not_abort_successful_command():
    def observer(event):
        raise ValueError("unavailable informational observer")

    FFmpegRunner()._run(
        [sys.executable, "-c", "print('out_time_us=100',flush=True)"],
        code="media_decode_failed",
        phase="proxy",
        progress=observer,
    )


def test_pipeline_does_not_extract_audio_when_source_is_silent(mp4, tmp_path, probe_data):
    probe_data["streams"] = probe_data["streams"][:1]
    source_meta = make_probe(probe_data).inspect(mp4)
    runner = MagicMock(spec=FFmpegRunner)
    pipeline = MediaPipeline(runner)
    pipeline.probe.inspect = Mock(return_value=copy.deepcopy(source_meta))
    result = pipeline.prepare(mp4, tmp_path / "attempt")
    runner.audio.assert_not_called()
    assert [artifact["kind"] for artifact in result["artifacts"]] == ["proxy"]
    assert runner.decode.call_count == 2


def test_pipeline_rejects_proxy_that_loses_audio_alignment(mp4, tmp_path, probe_data):
    source_meta = make_probe(probe_data).inspect(mp4)
    proxy_meta = {**source_meta, "audio_origin_us": 800_000}
    runner = MagicMock(spec=FFmpegRunner)
    pipeline = MediaPipeline(runner)
    pipeline.probe.inspect = Mock(side_effect=[source_meta, proxy_meta])
    pipeline.probe.inspect_audio = Mock(return_value={"duration_us": 2_000_000})
    with pytest.raises(MediaError) as error:
        pipeline.prepare(mp4, tmp_path / "attempt")
    assert error.value.code == "media_proxy_sync"
