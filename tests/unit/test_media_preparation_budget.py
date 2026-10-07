"""Long preparation budgets are bounded; complete validation remains mandatory."""

from unittest.mock import Mock

import pytest

from workers.rendering.media import FFmpegRunner, MediaAbort, MediaError, MediaPipeline


def test_long_source_budget_scales_but_respects_operator_cap():
    pipeline = MediaPipeline(FFmpegRunner(timeout_seconds=300), preparation_timeout_seconds=1800)
    assert pipeline.budget_seconds(496_002_000) == pytest.approx(1488.006)
    assert pipeline.budget_seconds(10_000_000) == 300
    assert pipeline.budget_seconds(7_200_000_000) == 1800


def test_fixed_budget_remains_compatible_for_callers_without_opt_in():
    pipeline = MediaPipeline(FFmpegRunner(timeout_seconds=30))
    assert pipeline.budget_seconds(496_002_000) == 30


def test_adaptive_budget_cannot_extend_existing_job_deadline(monkeypatch):
    runner = FFmpegRunner(timeout_seconds=300)
    runner.total_deadline = 800.0
    monkeypatch.setattr("workers.rendering.media.time.monotonic", lambda: 100.0)
    with runner.total_budget(1800):
        assert runner.total_deadline == 800.0
    assert runner.total_deadline == 800.0


def test_source_validation_reports_progress_and_propagates_abort(tmp_path):
    source = tmp_path / "fictitious.mp4"
    source.write_bytes(b"fictitious local fixture")
    runner = FFmpegRunner(cpu_threads=2)
    pipeline = MediaPipeline(runner, preparation_timeout_seconds=1800)
    metadata = {
        "duration_us": 496_002_000,
        "has_audio": False,
        "video_stream_index": 0,
        "audio_stream_index": None,
    }
    pipeline.probe.inspect = Mock(return_value=metadata)
    runner.proxy = Mock()

    def abort(event):
        assert event["phase"] == "source_validation"
        assert event["duration_us"] == 496_002_000
        raise MediaAbort("LEASE_LOST", "Fictitious lost lease")

    runner.decode = Mock(side_effect=lambda *args, **kw: kw["progress"]({"processed_us": 1}))
    with pytest.raises(MediaAbort, match="Fictitious"):
        pipeline.prepare(source, tmp_path / "attempt", abort)
    runner.proxy.assert_not_called()
    assert runner.timeout_seconds == 120
    assert runner.total_deadline is None


def test_decoder_and_encoder_receive_explicit_cpu_limits(tmp_path):
    source = tmp_path / "fictitious.mp4"
    source.write_bytes(b"fictitious local fixture")
    runner = FFmpegRunner(cpu_threads=2)
    runner._run = Mock(return_value=b"")
    runner.proxy(source, tmp_path / "proxy.mp4")
    args = runner._run.call_args.args[0]
    positions = [i for i, value in enumerate(args) if value == "-threads"]
    assert len(positions) == 2
    assert positions[0] < args.index("-i") < positions[1]
    assert all(args[i + 1] == "2" for i in positions)


@pytest.mark.parametrize("global_deadline,success", [(None, True), (700.0, False)])
def test_full_long_preparation_can_exceed_old_budget_without_exceeding_job_deadline(
    tmp_path, monkeypatch, global_deadline, success
):
    clock = [100.0]
    monkeypatch.setattr("workers.rendering.media.time.monotonic", lambda: clock[0])
    source = tmp_path / "fictitious.mp4"
    source.write_bytes(b"fictitious original preserved")
    runner = FFmpegRunner(timeout_seconds=300, cpu_threads=2)
    runner.total_deadline = global_deadline
    pipeline = MediaPipeline(runner, preparation_timeout_seconds=1800)
    metadata = {
        "duration_us": 496_002_000,
        "has_audio": True,
        "video_stream_index": 0,
        "audio_stream_index": 1,
        "audio_origin_us": 0,
        "audio_start_us": 0,
        "canonical_origin_us": 0,
        "canonical_origin_estimated": False,
    }

    def probe(*args):
        clock[0] += 2
        return metadata.copy()

    pipeline.probe.inspect = Mock(side_effect=probe)
    pipeline.probe.inspect_audio = Mock(return_value={"duration_us": 496_002_000})
    calls = []

    def run(arguments, *, code, phase, progress=None):
        seconds = 320 if phase in {"decode", "proxy"} else 10
        remaining = runner._remaining_timeout()
        calls.append((phase, remaining))
        if seconds > remaining:
            raise MediaError("media_timeout", "Fictitious bounded timeout")
        clock[0] += seconds
        if phase in {"audio", "proxy"}:
            from pathlib import Path

            Path(arguments[-1]).write_bytes(b"fictitious prepared fixture")
        if progress:
            progress({"processed_us": 496_002_000, "complete": True})
        return b""

    runner._run = run
    if success:
        result = pipeline.prepare(source, tmp_path / "attempt")
        assert len(result["artifacts"]) == 2
        assert clock[0] - 100 > 300
    else:
        with pytest.raises(MediaError) as caught:
            pipeline.prepare(source, tmp_path / "attempt")
        assert caught.value.code == "media_timeout"
        assert clock[0] <= global_deadline
    assert calls[0][1] > 300
    assert source.read_bytes() == b"fictitious original preserved"
    assert runner.timeout_seconds == 300
    assert runner.total_deadline == global_deadline


@pytest.mark.parametrize("threads", [True, 0, 17, 1.5])
def test_invalid_cpu_limits_rejected(threads):
    with pytest.raises(ValueError):
        FFmpegRunner(cpu_threads=threads)
