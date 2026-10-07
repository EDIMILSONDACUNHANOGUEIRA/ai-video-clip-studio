"""Bounded local energy-onset hints, not a musical beat or speech classifier."""

import numpy as np

from workers.rendering.media import FFmpegRunner, MediaAbort, MediaError, _source, _stream_index

RATE = 16000
WINDOW = 320
MAX_SECONDS = 30


def analyze_pcm(payload: bytes) -> dict:
    result = {
        "version": "energy-onsets-v1",
        "status": "unreliable",
        "tempo_bpm": None,
        "regularity": None,
        "onsets_us": [],
        "sampled_duration_us": 0,
        "sync_applied": False,
    }
    if len(payload) % 2 or len(payload) > RATE * MAX_SECONDS * 2:
        raise ValueError("Invalid bounded mono PCM")
    samples = np.frombuffer(payload, dtype="<i2").astype(np.float64) / 32768.0
    result["sampled_duration_us"] = len(samples) * 1_000_000 // RATE
    count = len(samples) // WINDOW
    if count < 100:
        return result
    envelope = np.sqrt(np.mean(samples[: count * WINDOW].reshape(count, WINDOW) ** 2, axis=1))
    result["energy_rms"] = round(float(np.sqrt(np.mean(samples**2))), 6)
    result["sample_peak"] = round(float(np.max(np.abs(samples))), 6)
    novelty = np.maximum(0, np.diff(envelope, prepend=envelope[0]))
    peak = float(novelty.max())
    if peak < 0.008:
        return result
    median = float(np.median(novelty))
    deviation = float(np.median(np.abs(novelty - median)))
    threshold = max(0.008, peak * 0.25, median + 4 * deviation)
    # Group neighboring windows into one onset and retain the strongest window.
    groups = []
    for index in np.flatnonzero(novelty >= threshold):
        index = int(index)
        if groups and index - groups[-1] < 10:
            if novelty[index] > novelty[groups[-1]]:
                groups[-1] = index
        else:
            groups.append(index)
    onsets = [index * WINDOW * 1_000_000 // RATE for index in groups[:128]]
    result["onsets_us"] = onsets
    if len(onsets) < 6:
        return result
    intervals = np.diff(onsets).astype(np.float64)
    interval = float(np.median(intervals))
    regularity = float(np.mean(np.abs(intervals - interval) <= interval * 0.15))
    result["regularity"] = round(regularity, 4)
    if 250_000 <= interval <= 1_500_000 and regularity >= 0.85:
        result.update(status="regular_pulse", tempo_bpm=round(60_000_000 / interval, 2))
    return result


def inspect_rhythm(source, runner, *, audio_stream_index, progress=None):
    try:
        if progress:
            progress({"phase": "music_rhythm", "processed_us": 0})
        bounded = FFmpegRunner(
            runner.ffmpeg_path, runner.ffprobe_path, min(3, runner._remaining_timeout())
        )
        arguments = bounded._input_command(_source(source), None)
        arguments.extend(
            [
                "-t",
                str(MAX_SECONDS),
                "-map",
                f"0:{_stream_index(audio_stream_index)}",
                "-vn",
                "-ac",
                "1",
                "-ar",
                str(RATE),
                "-c:a",
                "pcm_s16le",
                "-f",
                "s16le",
                "pipe:1",
            ]
        )
        pcm = bounded._run(arguments, code="MUSIC_RHYTHM_UNAVAILABLE", phase="music_rhythm")
        if progress:
            progress({"phase": "music_rhythm", "processed_us": 0})
        return analyze_pcm(pcm)
    except MediaAbort:
        raise
    except (MediaError, ValueError):
        return {
            "version": "energy-onsets-v1",
            "status": "unavailable",
            "tempo_bpm": None,
            "regularity": None,
            "onsets_us": [],
            "sampled_duration_us": 0,
            "sync_applied": False,
        }
