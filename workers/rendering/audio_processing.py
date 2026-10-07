"""Local bounded PCM evidence and fixed opt-in voice filters before mixing."""

import hashlib
import json
import math
import wave
from pathlib import Path
from uuid import uuid4

import numpy as np

from backend.schemas.audio_processing import AudioProcessingOptions, AudioProcessingPlan
from workers.rendering.edl import edit_decision_list
from workers.rendering.media import MediaAbort, MediaError, _destination, _source, _stream_index

RATE = 48000
MAX_US = 120_000_000
TARGET_RMS = 0.1  # -20 dBFS RMS; deliberately not a LUFS/true-peak measurement.
PEAK_CEILING = 0.88


def canonical_edl(edl):
    rebuilt = edit_decision_list(
        edl["source_start_us"],
        edl["source_end_us"],
        [
            {"start_us": s["source_start_us"], "end_us": s["source_end_us"]}
            for s in edl["intervals"]
        ],
    )
    if rebuilt != edl or rebuilt["source_end_us"] - rebuilt["source_start_us"] > MAX_US:
        raise ValueError("Audio processing requires the exact bounded canonical EDL")
    return rebuilt


def edl_digest(edl):
    return hashlib.sha256(
        json.dumps(canonical_edl(edl), sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _project_voice(edl, segments, complete):
    """Project known speech, retaining every segment and a 250 ms guard on gaps."""
    if complete is not True or not segments or len(segments) > 5000:
        return None
    voice = []
    for segment in segments:
        a, b = segment.get("start_us"), segment.get("end_us")
        words = segment.get("words")
        if (
            type(a) is int
            and type(b) is int
            and (b <= edl["source_start_us"] or a >= edl["source_end_us"])
        ):
            continue
        if (
            type(a) is not int
            or type(b) is not int
            or not 0 <= a < b
            or not words
            or len(words) > 5000
        ):
            return None
        for word in words:
            x, y = word.get("start_us"), word.get("end_us")
            if type(x) is not int or type(y) is not int or not a <= x < y <= b:
                return None
        for span in edl["intervals"]:
            x, y = max(a, span["source_start_us"]), min(b, span["source_end_us"])
            if x < y:
                offset = span["output_start_us"] - span["source_start_us"]
                voice.append((x + offset, y + offset))
    merged = []
    for a, b in sorted(voice):
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(b, merged[-1][1]))
        else:
            merged.append((a, b))
    return merged or None


def analyze_pcm(path, edl, segments, *, complete, check=lambda: None):
    """Stream a generated stereo PCM16 WAV; no private samples enter the report."""
    edl = canonical_edl(edl)
    voice = _project_voice(edl, segments, complete)
    if voice is None:
        return None
    gaps, previous = [], 0
    for a, b in voice:
        if a - 250_000 - previous >= 500_000:
            gaps.append((previous, a - 250_000))
        previous = max(previous, b + 250_000)
    if edl["output_duration_us"] - previous >= 500_000:
        gaps.append((previous, edl["output_duration_us"]))
    noise_gap = max(gaps, key=lambda gap: gap[1] - gap[0]) if gaps else None
    energy, voice_samples, peak = 0.0, 0, 0.0
    noise_blocks = []
    max_noise_blocks = 200  # At most four seconds of protected noise for FFT evidence.
    decoded_samples = 0
    with wave.open(str(path), "rb") as source:
        if (
            source.getnchannels(),
            source.getsampwidth(),
            source.getframerate(),
            source.getcomptype(),
        ) != (2, 2, RATE, "NONE"):
            raise ValueError("Expected generated stereo PCM16/48 kHz")
        expected = round(edl["output_duration_us"] * RATE / 1_000_000)
        if abs(source.getnframes() - expected) > 2:
            raise ValueError("Decoded voice does not match the canonical output duration")
        while payload := source.readframes(960):
            if decoded_samples % (RATE // 5) == 0:
                check()
            samples = np.frombuffer(payload, dtype="<i2").astype(np.float64).reshape(-1, 2) / 32768
            count = len(samples)
            start_us = decoded_samples * 1_000_000 // RATE
            end_us = (decoded_samples + count) * 1_000_000 // RATE
            peak = max(peak, float(np.max(np.abs(samples))))
            if any(a <= start_us and end_us <= b for a, b in voice):
                energy += float(np.sum(samples**2))
                voice_samples += count
            if (
                len(noise_blocks) < max_noise_blocks
                and end_us - start_us == 20_000
                and noise_gap is not None
                and noise_gap[0] <= start_us
                and end_us <= noise_gap[1]
            ):
                noise_blocks.append(samples)
            decoded_samples += count
            if decoded_samples > RATE * MAX_US // 1_000_000:
                raise ValueError("Generated voice exceeds the bounded analysis window")
    measured = {
        "voice_rms": math.sqrt(energy / (voice_samples * 2)) if voice_samples else 0,
        "sample_peak": peak,
        "measured_voice_us": voice_samples * 1_000_000 // RATE,
        "noise_rms": None,
        "noise_flatness": None,
        "measured_noise_us": 0,
        "noise_stationary": False,
    }
    if noise_gap is not None and len(noise_blocks) >= 25:
        blocks = np.stack(noise_blocks)
        rms = np.sqrt(np.mean(blocks**2, axis=(1, 2)))
        average = float(np.mean(rms))
        # Use the stronger channel; stereo phase cancellation must not hide noise.
        channel_energy = np.mean(blocks**2, axis=(0, 1))
        signal = blocks[:, :, int(np.argmax(channel_energy))]
        spectra = np.abs(np.fft.rfft(signal * np.hanning(signal.shape[1]), axis=1)) ** 2
        frequencies = np.fft.rfftfreq(signal.shape[1], d=1 / RATE)
        # AAC/MP3 can suppress high bins. Measure broadband noise only in the
        # declared voice band, rather than mistaking codec low-pass for tonality.
        spectra = spectra[:, (frequencies >= 200) & (frequencies <= 8000)]
        flatness = np.exp(np.mean(np.log(np.maximum(spectra, 1e-16)), axis=1)) / np.maximum(
            np.mean(spectra, axis=1), 1e-16
        )
        measured.update(
            noise_rms=average,
            noise_flatness=float(np.median(flatness)),
            measured_noise_us=len(noise_blocks) * 20_000,
            noise_stationary=average > 0 and float(np.std(rms)) / average <= 0.25,
        )
    return measured


def plan_from_measurements(options, edl, measurements, *, volume=1, unavailable="unavailable"):
    options = AudioProcessingOptions.model_validate(
        options.model_dump() if hasattr(options, "model_dump") else options
    )
    values = dict(options=options, edl_sha256=edl_digest(edl), input_volume=volume)
    values["normalization_reason"] = unavailable if options.normalize_audio else "disabled"
    values["noise_reason"] = unavailable if options.reduce_noise else "disabled"
    if not measurements:
        return AudioProcessingPlan(**values)
    values.update(
        {
            name: measurements[name]
            for name in (
                "voice_rms",
                "sample_peak",
                "noise_rms",
                "noise_flatness",
                "measured_voice_us",
                "measured_noise_us",
            )
        }
    )
    if volume == 0:
        values.update(
            normalization_reason="muted" if options.normalize_audio else "disabled",
            noise_reason="muted" if options.reduce_noise else "disabled",
        )
    elif measurements["voice_rms"] < 0.0005 or measurements["measured_voice_us"] < 250_000:
        values.update(
            normalization_reason="voice_unavailable" if options.normalize_audio else "disabled",
            noise_reason="voice_unavailable" if options.reduce_noise else "disabled",
        )
    else:
        if options.normalize_audio:
            if volume != 1:
                values["normalization_reason"] = "manual_volume_preserved"
            else:
                gain = min(6, max(-6, 20 * math.log10(TARGET_RMS / measurements["voice_rms"])))
                headroom = 20 * math.log10(PEAK_CEILING / max(measurements["sample_peak"], 1e-12))
                limited = gain > headroom
                gain = max(-6, min(gain, headroom))
                values.update(
                    gain_db=gain,
                    normalization_reason="balanced"
                    if abs(gain) <= 0.01
                    else "peak_limited"
                    if limited
                    else "applied",
                )
        if options.reduce_noise:
            noise = measurements["noise_rms"]
            values["noise_reason"] = "no_protected_gap" if noise is None else "noise_not_eligible"
            if (
                noise is not None
                and 0.002 <= noise <= 0.03
                and measurements["noise_flatness"] >= 0.3
                and measurements["noise_stationary"]
                and measurements["voice_rms"] >= noise * 3
            ):
                values.update(
                    noise_reduction_db=6,
                    noise_floor_dbfs=max(-60, min(-25, 20 * math.log10(noise))),
                    noise_reason="applied",
                )
    return AudioProcessingPlan(**values)


def processing_filter(plan, edl, *, volume):
    if plan is None:
        return ""
    plan = AudioProcessingPlan.model_validate(
        plan.model_dump() if hasattr(plan, "model_dump") else plan
    )
    if plan.edl_sha256 != edl_digest(edl) or plan.input_volume != volume:
        raise ValueError("Audio processing evidence does not match this EDL/manual volume")
    filters = []
    if plan.noise_removal_applied:
        filters.append(f"afftdn=nr=6:nf={plan.noise_floor_dbfs:.6f}:tn=0")
    if plan.normalization_applied:
        filters.append(f"volume={plan.gain_db:.6f}dB")
    return ",".join(filters)


def prepare_audio_processing(
    source,
    workspace,
    metadata,
    edl,
    segments,
    options,
    *,
    runner,
    complete,
    volume=1,
    check=lambda: None,
):
    options = AudioProcessingOptions.model_validate(
        options.model_dump() if hasattr(options, "model_dump") else options
    )
    if not options.normalize_audio and not options.reduce_noise:
        return None
    edl = canonical_edl(edl)
    if not metadata.get("has_audio"):
        return plan_from_measurements(options, edl, None, volume=volume, unavailable="no_audio")
    if _project_voice(edl, segments, complete) is None:
        return plan_from_measurements(
            options, edl, None, volume=volume, unavailable="alignment_unavailable"
        )
    source = _source(source)
    destination = _destination(Path(workspace) / f"voice-analysis-{uuid4().hex}.wav", source)
    start = (metadata["canonical_origin_us"] + edl["source_start_us"]) / 1e6
    source_duration = (edl["source_end_us"] - edl["source_start_us"]) / 1e6
    seek = max(0, start - (metadata.get("format_start_us") or 0) / 1e6 - 2)
    count = len(edl["intervals"])
    filters = [
        f"[0:{_stream_index(metadata['audio_stream_index'])}]asetpts=PTS-{start:.6f}/TB,aresample=async=1:first_pts=0,aformat=sample_rates=48000:channel_layouts=stereo,apad,atrim=duration={source_duration:.6f},asplit={count}"
        + "".join(f"[s{i}]" for i in range(count))
    ]
    for index, span in enumerate(edl["intervals"]):
        a = (span["source_start_us"] - edl["source_start_us"]) / 1e6
        b = (span["source_end_us"] - edl["source_start_us"]) / 1e6
        filters.append(
            f"[s{index}]atrim=start={a:.6f}:end={b:.6f},asetpts=PTS-{a:.6f}/TB[a{index}]"
        )
    filters.append("".join(f"[a{i}]" for i in range(count)) + f"concat=n={count}:v=0:a=1[out]")
    command = [
        runner.ffmpeg_path,
        "-hide_banner",
        "-v",
        "error",
        "-nostdin",
        "-n",
        "-copyts",
        "-progress",
        "pipe:1",
        "-nostats",
        "-threads",
        "2",
        "-protocol_whitelist",
        "file,pipe",
        "-seek_timestamp",
        "0",
        "-ss",
        f"{seek:.6f}",
        "-i",
        str(source),
        "-filter_complex",
        ";".join(filters),
        "-map",
        "[out]",
        "-vn",
        "-t",
        f"{edl['output_duration_us'] / 1e6:.6f}",
        "-c:a",
        "pcm_s16le",
        "-f",
        "wav",
        str(destination),
    ]
    try:
        check()
        with runner.total_budget():
            runner._run(
                command,
                code="AUDIO_PROCESSING_UNAVAILABLE",
                phase="audio_processing",
                progress=lambda event: check(),
            )

            def bounded_check():
                check()
                runner._remaining_timeout()

            measured = analyze_pcm(
                destination, edl, segments, complete=complete, check=bounded_check
            )
        return plan_from_measurements(options, edl, measured, volume=volume)
    except MediaAbort:
        raise
    except (MediaError, OSError, ValueError, wave.Error):
        check()  # Never turn a global deadline/cancellation into an optional fallback.
        return plan_from_measurements(options, edl, None, volume=volume)
