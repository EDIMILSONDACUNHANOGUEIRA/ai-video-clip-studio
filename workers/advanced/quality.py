"""A measured advisory gate over an already authorized local export.

This agent never changes the edit. FAIL means a technical expectation was not
met; sparse visual/audio/reading heuristics only produce warnings.
"""

from __future__ import annotations

import hashlib
import math
import struct
from pathlib import Path

from backend.schemas.advanced_quality import (
    ProfessionalQualityReport,
    QualityCheck,
    QualityMeasurements,
)
from workers.rendering.media import FFmpegRunner, MediaAbort, MediaError, MediaProbe, _source


def media_sha256(path: Path, *, check=lambda: None) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while content := stream.read(1024 * 1024):
            check()
            digest.update(content)
    check()
    return digest.hexdigest()


def sample_times(duration_us: int, *, context_times_us=(), maximum=8) -> list[int]:
    if type(duration_us) is not int or not 0 < duration_us <= 14_400_000_000:
        raise ValueError("Invalid duration")
    if type(maximum) is not int or not 1 <= maximum <= 8:
        raise ValueError("Invalid frame budget")
    if len(context_times_us) > 64 or any(type(t) is not int for t in context_times_us):
        raise ValueError("Invalid context times")
    last = max(0, duration_us - max(1, min(100_000, duration_us // 2)))
    # Important output moments get priority, then uniform coverage. Context is
    # on the rendered OUTPUT timeline, never arbitrary source timestamps.
    preferred = sorted(set(t for t in context_times_us if 0 <= t <= last))[:maximum]
    coverage = [last * i // max(1, maximum - 1) for i in range(maximum)]
    chosen = list(dict.fromkeys(preferred + coverage))[:maximum]
    return sorted(chosen)


def gray_frame(runner, path, metadata, time_us) -> bytes:
    seek_us = max(0, time_us + metadata["canonical_origin_us"] - (metadata["format_start_us"] or 0))
    args = [
        runner.ffmpeg_path,
        "-hide_banner",
        "-v",
        "error",
        "-nostdin",
        "-protocol_whitelist",
        "file,pipe",
        "-ss",
        f"{seek_us / 1e6:.6f}",
    ]
    if runner.cpu_threads:
        args.extend(["-threads", str(runner.cpu_threads)])
    args.extend(
        [
            "-i",
            str(path),
            "-map",
            f"0:{metadata['video_stream_index']}",
            "-an",
            "-vf",
            "scale=128:128,format=gray",
            "-frames:v",
            "1",
            "-f",
            "rawvideo",
            "pipe:1",
        ]
    )
    pixels = runner._run(args, code="QUALITY_FRAME_FAILED", phase="quality")
    if len(pixels) != 128 * 128:
        raise MediaError("QUALITY_FRAME_MISSING", "Uma amostra visual não pôde ser lida.")
    return pixels


def frame_period_us(metadata: dict) -> int:
    """One frame of the probed stream; 30 fps when the rate is absent or implausible."""
    for key in ("avg_frame_rate", "r_frame_rate"):
        numerator, _, denominator = str(metadata.get(key) or "").partition("/")
        try:
            rate = int(numerator) / int(denominator or 1)
        except (ValueError, ZeroDivisionError):
            continue
        if 1 <= rate <= 240:
            return math.ceil(1_000_000 / rate)
    return 33_334


def frame_difference(first: bytes, second: bytes) -> float:
    """Mean absolute difference of two 128x128 grayscale samples, 0..1."""
    if len(first) != len(second) or len(first) != 128 * 128:
        raise ValueError("Expected two bounded grayscale frames")
    return sum(abs(a - b) for a, b in zip(first, second, strict=True)) / (len(first) * 255)


def approximate_loudness(blocks):
    """Gated mean square of high-passed 400 ms blocks, in LUFS-like units.

    Mono 8 kHz approximation of the BS.1770 gating; not a certified meter.
    """
    powers = [p for p in blocks if p > 0 and -0.691 + 10 * math.log10(p) > -70]
    if not powers:
        return None
    relative = -0.691 + 10 * math.log10(sum(powers) / len(powers)) - 10
    gated = [p for p in powers if -0.691 + 10 * math.log10(p) > relative]
    return round(-0.691 + 10 * math.log10(sum(gated) / len(gated)), 2)


def frame_metrics(pixels: bytes) -> dict:
    if len(pixels) != 128 * 128:
        raise ValueError("Expected bounded grayscale frame")
    count = len(pixels)
    mean = sum(pixels) / count
    variance = sum((p - mean) ** 2 for p in pixels) / count
    differences = sum(
        abs(pixels[y * 128 + x] - pixels[y * 128 + x - 1])
        for y in range(128)
        for x in range(1, 128)
    ) + sum(abs(pixels[i] - pixels[i - 128]) for i in range(128, count))
    return {
        "mean_luma": mean / 255,
        "contrast": math.sqrt(variance) / 255,
        "edge_difference": differences / (2 * 128 * 127 * 255),
        "near_black_pixel_fraction": sum(p <= 8 for p in pixels) / count,
    }


def caption_measurements(cues, duration_us, style=None):
    if not isinstance(cues, (list, tuple)) or len(cues) > 5000:
        raise ValueError("Invalid caption budget")
    fast = short = invalid = 0
    maximum_cps = 0.0
    for cue in cues:
        if not isinstance(cue, dict):
            raise ValueError("Invalid caption cue")
        start, end, text = cue.get("start_us"), cue.get("end_us"), cue.get("text")
        if type(start) is not int or type(end) is not int or not isinstance(text, str):
            raise ValueError("Invalid caption timing")
        if len(text) > 2000:
            raise ValueError("Caption text exceeds budget")
        if not 0 <= start < end <= duration_us:
            invalid += 1
            continue
        cps = len(" ".join(text.split())) * 1_000_000 / (end - start)
        maximum_cps = max(maximum_cps, cps)
        fast += cps > 22
        short += end - start < 300_000
    unsafe_anchor = False
    if style is not None:
        if not isinstance(style, dict):
            raise ValueError("Invalid caption style")
        for key, default in (("x", 0.5), ("y", 0.82)):
            value = style.get(key, default)
            if (
                isinstance(value, bool)
                or not isinstance(value, (float, int))
                or not math.isfinite(value)
            ):
                raise ValueError("Invalid caption anchor")
            unsafe_anchor |= not 0.1 <= value <= 0.9
    return {
        "caption_cues": len(cues),
        "fast_caption_cues": fast,
        "short_caption_cues": short,
        "out_of_bounds_caption_cues": invalid,
        "maximum_caption_characters_per_second": maximum_cps if cues else None,
    }, unsafe_anchor


class ProfessionalQualityGate:
    def __init__(self, runner: FFmpegRunner):
        self.runner = runner

    def run(
        self,
        path,
        *,
        expected_duration_us=None,
        expected_size=(1080, 1920),
        expected_audio=None,
        captions=(),
        caption_style=None,
        expected_sha256=None,
        check=lambda: None,
    ) -> ProfessionalQualityReport:
        if expected_duration_us is not None and (
            type(expected_duration_us) is not int or not 0 < expected_duration_us <= 14_400_000_000
        ):
            raise ValueError("Invalid expected duration")
        if expected_audio is not None and type(expected_audio) is not bool:
            raise ValueError("Invalid expected audio")
        if expected_size is not None and (
            not isinstance(expected_size, tuple)
            or len(expected_size) != 2
            or any(type(v) is not int or not 1 <= v <= 16384 for v in expected_size)
        ):
            raise ValueError("Invalid expected dimensions")
        if expected_sha256 is not None and (
            not isinstance(expected_sha256, str)
            or len(expected_sha256) != 64
            or any(c not in "0123456789abcdef" for c in expected_sha256)
        ):
            raise ValueError("Invalid expected checksum")
        checks, recommendations, measured = [], [], {}
        decoded, digest = False, None

        def add(code, status, message):
            checks.append(QualityCheck(code=code, status=status, message=message))

        def remaining():
            check()
            self.runner._remaining_timeout()

        with self.runner.total_budget():
            try:
                remaining()
                path = _source(path)
                digest = media_sha256(path, check=remaining)
                if expected_sha256 is not None and expected_sha256 != digest:
                    raise MediaError(
                        "QUALITY_SOURCE_MISMATCH",
                        "A revisão recebeu um arquivo diferente do autorizado.",
                    )
                metadata = MediaProbe(self.runner).inspect(path, max_duration_seconds=14400)
                measured.update(
                    duration_us=metadata["duration_us"],
                    width=metadata["width"],
                    height=metadata["height"],
                )
                self.runner.decode(
                    path,
                    video_stream_index=metadata["video_stream_index"],
                    audio_stream_index=metadata["audio_stream_index"],
                    progress=lambda _: remaining(),
                )
                decoded = True
                add("FULL_DECODE", "PASS", "Todos os streams selecionados foram decodificados.")
                duration_ok = (
                    expected_duration_us is None
                    or abs(metadata["duration_us"] - expected_duration_us) <= 70_000
                )
                add(
                    "EXPECTED_DURATION",
                    "PASS" if duration_ok else "FAIL",
                    "Comparação da duração com o intervalo de saída solicitado, tolerância de 70 ms.",
                )
                size_ok = (
                    expected_size is None
                    or (metadata["width"], metadata["height"]) == expected_size
                )
                add(
                    "EXPECTED_DIMENSIONS",
                    "PASS" if size_ok else "FAIL",
                    "Comparação da resolução codificada com a resolução solicitada.",
                )
                audio_ok = expected_audio is None or metadata["has_audio"] is expected_audio
                add(
                    "EXPECTED_AUDIO",
                    "PASS" if audio_ok else "FAIL",
                    "Comparação da presença de áudio com os streams esperados.",
                )
                square = metadata["sample_aspect_ratio"] in {None, "N/A", "0:1", "1:1"}
                upright = metadata["rotation_degrees"] % 360 == 0
                add(
                    "DISPLAY_GEOMETRY",
                    "PASS"
                    if square and upright
                    else "FAIL"
                    if expected_size is not None
                    else "WARNING",
                    "A resolução de saída esperada exige pixels quadrados e ausência de rotação residual.",
                )
            except MediaAbort:
                raise
            except (MediaError, OSError):
                add(
                    "MEDIA_VALIDATION_FAILED",
                    "FAIL",
                    "Não foi possível conferir checksum, metadados e decodificação dentro do limite técnico.",
                )
                recommendations.append(
                    "Confira o arquivo e o limite de processamento antes de publicar esta versão."
                )
                return self._report(checks, measured, recommendations, decoded, digest)

            frames, raw_frames = [], {}
            for time_us in sample_times(metadata["duration_us"]):
                try:
                    remaining()
                    raw_frames[time_us] = gray_frame(self.runner, path, metadata, time_us)
                    frames.append(frame_metrics(raw_frames[time_us]))
                except MediaAbort:
                    raise
                except MediaError:
                    add(
                        "VISUAL_SAMPLING_INCOMPLETE",
                        "WARNING",
                        "A análise visual está limitada às amostras que puderam ser extraídas.",
                    )
                    break
            if frames:
                black = sum(f["near_black_pixel_fraction"] >= 0.98 for f in frames)
                measured.update(
                    sampled_frames=len(frames),
                    near_black_samples=black,
                    mean_luma=sum(f["mean_luma"] for f in frames) / len(frames),
                    near_black_pixel_fraction=sum(f["near_black_pixel_fraction"] for f in frames)
                    / len(frames),
                )
                add(
                    "NEAR_BLACK_SAMPLES",
                    "WARNING" if black else "PASS",
                    "Até oito frames foram amostrados; escuro pode ser uma escolha de edição.",
                )
                if black:
                    recommendations.append(
                        "Revise os frames quase pretos; transições e cenas escuras podem ser intencionais."
                    )

            # Motion: a frozen picture 0.5 s later, or duplicated neighbouring frames.
            frozen, duplicates, pairs = 0, 0, 0
            period_us = frame_period_us(metadata)
            for time_us, first in list(raw_frames.items())[:6]:
                try:
                    detail = frame_metrics(first)["edge_difference"] > 0.01
                    later = time_us + 500_000
                    if detail and later < metadata["duration_us"]:
                        remaining()
                        later_frame = gray_frame(self.runner, path, metadata, later)
                        frozen += frame_difference(first, later_frame) < 0.002
                    neighbour = time_us + period_us
                    if detail and neighbour < metadata["duration_us"]:
                        remaining()
                        next_frame = gray_frame(self.runner, path, metadata, neighbour)
                        duplicates += frame_difference(first, next_frame) < 0.001
                        pairs += 1
                except MediaAbort:
                    raise
                except MediaError:
                    break
            if raw_frames:
                measured.update(
                    frozen_samples=frozen,
                    duplicate_frame_fraction=duplicates / pairs if pairs else None,
                )
                add(
                    "FROZEN_SAMPLES",
                    "WARNING" if frozen >= 2 else "PASS",
                    "Amostras com detalhe idênticas após 0,5 s; uma imagem estática pode ser intencional.",
                )
                many = pairs >= 3 and duplicates / pairs > 0.5
                add(
                    "DUPLICATED_FRAMES",
                    "WARNING" if many else "PASS",
                    "Quadros vizinhos repetidos em excesso indicam conversão de FPS ou travamento.",
                )
                if frozen >= 2 or many:
                    recommendations.append(
                        "Assista aos trechos sinalizados: há imagem congelada ou quadros repetidos."
                    )

            if metadata["has_audio"]:
                windows, count, saturated, peak = 0, 0, 0, 0.0
                blocks = []
                window_us = min(8_000_000, metadata["duration_us"])
                starts = sorted(
                    {
                        0,
                        max(0, (metadata["duration_us"] - window_us) // 2),
                        max(0, metadata["duration_us"] - window_us),
                    }
                )
                for time_us in starts:
                    try:
                        remaining()
                        seek_us = max(
                            0,
                            time_us
                            + metadata["canonical_origin_us"]
                            - (metadata["format_start_us"] or 0),
                        )
                        args = [
                            self.runner.ffmpeg_path,
                            "-hide_banner",
                            "-v",
                            "error",
                            "-nostdin",
                            "-protocol_whitelist",
                            "file,pipe",
                            "-ss",
                            f"{seek_us / 1e6:.6f}",
                            "-i",
                            str(path),
                            "-map",
                            f"0:{metadata['audio_stream_index']}",
                            "-vn",
                            "-t",
                            f"{window_us / 1e6:.6f}",
                            "-ac",
                            "1",
                            "-ar",
                            "8000",
                            "-c:a",
                            "pcm_s16le",
                            "-f",
                            "s16le",
                            "pipe:1",
                        ]
                        raw = self.runner._run(args, code="QUALITY_AUDIO_FAILED", phase="quality")
                        if not raw or len(raw) % 2 or len(raw) > 128000:
                            raise MediaError(
                                "QUALITY_AUDIO_MISSING", "Uma amostra de áudio não pôde ser lida."
                            )
                        # Each window restarts the filter; its first block only settles it.
                        window_blocks, block, block_count = [], 0.0, 0
                        previous_x = previous_y = 0.0
                        for (value,) in struct.iter_unpack("<h", raw):
                            amplitude = abs(value) / 32768
                            peak = max(peak, amplitude)
                            saturated += abs(value) >= 32760
                            # ~60 Hz one-pole high-pass before 400 ms mean-square blocks.
                            sample = value / 32768
                            previous_y = 0.955 * (previous_y + sample - previous_x)
                            previous_x = sample
                            block += previous_y * previous_y
                            block_count += 1
                            if block_count == 3200:
                                window_blocks.append(block / block_count)
                                block, block_count = 0.0, 0
                        blocks.extend(window_blocks[1:])
                        count += len(raw) // 2
                        windows += 1
                    except MediaAbort:
                        raise
                    except MediaError:
                        add(
                            "AUDIO_SAMPLING_INCOMPLETE",
                            "WARNING",
                            "A análise de áudio está limitada às janelas PCM disponíveis.",
                        )
                        break
                if count:
                    measured.update(
                        sampled_audio_windows=windows,
                        pcm_sample_count=count,
                        sample_peak=peak,
                        saturated_sample_fraction=saturated / count,
                    )
                    clipping = saturated / count > 0.005
                    add(
                        "SAMPLED_AUDIO_SATURATION",
                        "WARNING" if clipping else "PASS",
                        "A saturação foi medida em PCM mono reamostrado; não equivale a true peak ou LUFS.",
                    )
                    if clipping:
                        recommendations.append(
                            "Ouça o áudio e revise ganho/mixagem: as janelas amostradas contêm saturação."
                        )
                    loudness = approximate_loudness(blocks)
                    measured["approximate_loudness_lufs"] = loudness
                    if loudness is not None:
                        unusual = loudness < -24 or loudness > -8
                        add(
                            "LOUDNESS_APPROXIMATE",
                            "WARNING" if unusual else "PASS",
                            "Loudness aproximado (mono 8 kHz, gating BS.1770); não substitui medidor certificado.",
                        )
                        if unusual:
                            recommendations.append(
                                "O volume percebido está fora da faixa usual (-24 a -8 LUFS); "
                                "considere a normalização medida."
                            )
                elif not any(c.code == "AUDIO_SAMPLING_INCOMPLETE" for c in checks):
                    add(
                        "AUDIO_SAMPLING_INCOMPLETE",
                        "WARNING",
                        "Não houve PCM disponível para medir saturação.",
                    )

            try:
                caption_data, unsafe_anchor = caption_measurements(
                    captions, metadata["duration_us"], caption_style
                )
                measured.update(caption_data)
                timed = sorted(
                    (c["start_us"], c["end_us"]) for c in captions if isinstance(c, dict)
                )
                overlapping = sum(a[1] > b[0] + 10_000 for a, b in zip(timed, timed[1:], strict=False))
                measured["overlapping_caption_cues"] = overlapping
                add(
                    "CAPTION_OVERLAP",
                    "WARNING" if overlapping else "PASS",
                    "Legendas exportadas sobrepostas no tempo competem pela leitura.",
                )
                invalid = caption_data["out_of_bounds_caption_cues"]
                add(
                    "CAPTION_TIMELINE",
                    "WARNING" if invalid else "PASS",
                    "Os intervalos declarados das legendas foram comparados à duração de saída.",
                )
                fast = caption_data["fast_caption_cues"] or caption_data["short_caption_cues"]
                add(
                    "CAPTION_READING_HEURISTIC",
                    "WARNING" if fast else "PASS",
                    "Aviso heurístico acima de 22 caracteres/s ou duração menor que 300 ms; não mede compreensão.",
                )
                if fast:
                    recommendations.append(
                        "Revise as legendas rápidas ou curtas considerando a velocidade de fala e o estilo escolhido."
                    )
                if invalid:
                    recommendations.append(
                        "Confira os intervalos das legendas fora da duração final."
                    )
                if unsafe_anchor:
                    add(
                        "CAPTION_ANCHOR_MARGIN",
                        "WARNING",
                        "A âncora declarada está fora da margem de 10%; os limites de glifos não foram medidos.",
                    )
                    recommendations.append("Revise a posição das legendas na prévia final.")
            except ValueError:
                add(
                    "CAPTION_REVIEW_UNAVAILABLE",
                    "WARNING",
                    "Os dados de legendas não puderam ser conferidos no contrato esperado.",
                )
            try:
                if media_sha256(path, check=remaining) != digest:
                    add(
                        "MEDIA_CHANGED_DURING_REVIEW",
                        "FAIL",
                        "O arquivo inspecionado mudou durante a revisão; o relatório não autoriza sua publicação.",
                    )
            except MediaAbort:
                raise
            except (OSError, MediaError):
                add(
                    "FINAL_CHECKSUM_UNAVAILABLE",
                    "WARNING",
                    "O checksum final não pôde ser conferido dentro do orçamento.",
                )
            return self._report(checks, measured, recommendations, decoded, digest)

    @staticmethod
    def _report(checks, measured, recommendations, decoded, digest):
        status = (
            "FAIL"
            if any(c.status == "FAIL" for c in checks)
            else "WARNING"
            if any(c.status == "WARNING" for c in checks)
            else "PASS"
        )
        return ProfessionalQualityReport(
            status=status,
            decoded=decoded,
            inspected_sha256=digest,
            checks=checks,
            measurements=QualityMeasurements(**measured),
            recommendations=recommendations,
        )


class QualityAgent(ProfessionalQualityGate):
    """Named orchestration adapter; recommendations never mutate an edit."""
