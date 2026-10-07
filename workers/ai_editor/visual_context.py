"""Small local RGB samples, using the existing verified face detector and runner."""

import hashlib
from dataclasses import dataclass

from backend.schemas.editing import EditingContext
from backend.schemas.understanding import FaceBox, VisualContext, VisualFrame
from workers.reframing.tracking import ReframePlanner
from workers.rendering.media import MediaAbort, MediaError, _source


@dataclass(frozen=True)
class VisualSamples:
    context: VisualContext
    # Private JPEG bytes are transient, never included in plans, logs or API responses.
    images: tuple[bytes, ...] = ()


class VisualContextBuilder:
    MAX_FRAMES = 8

    @staticmethod
    def select(context):
        context = EditingContext.model_validate(context.model_dump())
        first, last = context.start_us, max(context.start_us, context.end_us - 100_000)
        candidates = {first: {"boundary"}, last: {"boundary"}}

        def add(time_us, reason):
            if first <= time_us <= last:
                candidates.setdefault(time_us, set()).add(reason)

        # Important transcript moments and large scene changes have priority.
        for index in context.key_segment_indices[:3]:
            add(max(first, context.segments[index].start_us), "key_moment")
        scenes = sorted(context.scenes, key=lambda s: s.change_score, reverse=True)
        for scene in scenes[:3]:
            add(max(first, scene.start_us), "scene_start")
            add(
                (max(first, scene.start_us) + min(context.end_us, scene.end_us)) // 2,
                "scene_middle",
            )
        for index in range(1, 7):
            add(first + (last - first) * index // 7, "coverage")
        priority = {
            "boundary": 0,
            "key_moment": 1,
            "scene_start": 2,
            "scene_middle": 3,
            "coverage": 4,
        }
        selected = sorted(candidates, key=lambda t: (min(priority[r] for r in candidates[t]), t))[
            :8
        ]
        return [(t, sorted(candidates[t])) for t in sorted(selected)]

    def build(self, source, metadata, context, *, runner, check=lambda: None, landmarks=None):
        source = _source(source)
        selected = self.select(context)
        cv2, np, detector, warning = ReframePlanner._detector()
        if cv2 is None or np is None:
            return VisualSamples(VisualContext(warnings=[warning or "VISUAL_ANALYSIS_UNAVAILABLE"]))
        width, height = metadata["width"], metadata["height"]
        sar = str(metadata.get("sample_aspect_ratio") or "1:1").split(":")
        width *= float(sar[0]) / float(sar[1]) if len(sar) == 2 and sar[0] != "0" else 1
        if abs(metadata.get("rotation_degrees", 0)) % 180 == 90:
            width, height = height, width
        ratio = min(320 / width, 320 / height)
        w, h = max(24, round(width * ratio)), max(24, round(height * ratio))
        frames, images, warnings, previous = [], [], [warning] if warning else [], None
        with runner.total_budget():
            for time_us, reasons in selected:
                check()
                absolute = time_us + metadata["canonical_origin_us"]
                seek = max(0, absolute - (metadata["format_start_us"] or 0))
                args = [
                    runner.ffmpeg_path,
                    "-hide_banner",
                    "-v",
                    "error",
                    "-nostdin",
                    "-protocol_whitelist",
                    "file,pipe",
                    "-seek_timestamp",
                    "0",
                    "-ss",
                    f"{seek / 1e6:.6f}",
                    "-i",
                    str(source),
                    "-map",
                    f"0:{metadata['video_stream_index']}",
                    "-an",
                    "-vf",
                    f"scale={w}:{h},format=rgb24",
                    "-frames:v",
                    "1",
                    "-f",
                    "rawvideo",
                    "pipe:1",
                ]
                try:
                    raw = runner._run(args, code="VISUAL_SAMPLE_FAILED", phase="understanding")
                except MediaAbort:
                    raise
                except MediaError as exc:
                    if exc.code == "media_timeout":
                        raise
                    warnings.append("VISUAL_SAMPLE_FAILED")
                    continue
                if len(raw) != w * h * 3:
                    warnings.append("VISUAL_SAMPLE_MISSING")
                    continue
                rgb = np.frombuffer(raw, dtype=np.uint8).reshape(h, w, 3)
                gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
                faces = (
                    detector.detectMultiScale(
                        gray, scaleFactor=1.1, minNeighbors=4, minSize=(24, 24)
                    )
                    if detector is not None
                    else []
                )
                encoded, jpeg = cv2.imencode(
                    ".jpg", cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR), [cv2.IMWRITE_JPEG_QUALITY, 75]
                )
                if not encoded or jpeg.nbytes > 180_000:
                    warnings.append("VISUAL_SAMPLE_MISSING")
                    continue
                content = jpeg.tobytes()
                frames.append(
                    VisualFrame(
                        time_us=time_us,
                        reasons=reasons,
                        brightness=float(gray.mean()) / 255,
                        change_from_previous=None
                        if previous is None
                        else float(cv2.absdiff(gray, previous).mean()) / 255,
                        faces=[
                            FaceBox(
                                x=float(x) / w,
                                y=float(y) / h,
                                width=float(fw) / w,
                                height=float(fh) / h,
                            )
                            for x, y, fw, fh in faces[:20]
                        ],
                        sha256=hashlib.sha256(content).hexdigest(),
                    )
                )
                images.append(content)
                previous = gray
                check()
        if landmarks is not None and images:
            observations = landmarks.analyze_samples(
                tuple(images), tuple(f.time_us for f in frames), check=check,
                fallback_faces=tuple(tuple(f.faces) for f in frames),
            )
            frames = [
                VisualFrame.model_validate({**frame.model_dump(), "landmarks": observation.model_dump()})
                for frame, observation in zip(frames, observations, strict=True)
            ]
        return VisualSamples(
            VisualContext(
                frames=frames,
                face_detection_available=detector is not None,
                warnings=sorted(set(warnings)),
            ),
            tuple(images),
        )
