import pytest

from backend.schemas.landmarks import LandmarkRegion, LandmarkSample
from workers.reframing.face_association import (
    FaceAssociation,
    detect_modern_batches,
    stable_initial_face,
)


def test_larger_second_face_does_not_replace_target_and_loss_holds_then_reacquires():
    pytest.importorskip("scipy")
    association = FaceAssociation()
    face = (0.1, 0.2, 0.3, 0.4, 0.95)
    other = (0.5, 0.1, 0.95, 0.6, 0.95)
    assert association.choose([face], 0, (0.2, 0.3))[:4] == face[:4]
    assert association.choose([face, other], 400_000, (0.2, 0.3))[:4] == face[:4]
    assert association.choose([other], 800_000, (0.2, 0.3)) is None
    assert association.choose([other], 1_200_000, (0.2, 0.3)) is None
    assert association.choose([other], 3_500_000, (0.2, 0.3))[:4] == other[:4]
    assert association.choose([face], 4_000_000, (0.2, 0.3), scene_reset=True)[:4] == face[:4]


def test_inference_batches_cover_all_64_samples_and_preserve_empty_modern_observations():
    calls = []

    class Service:
        def analyze_samples(self, images, times, **kwargs):
            calls.append(times)
            return tuple(
                LandmarkSample(
                    time_us=t,
                    provider="mediapipe_tasks",
                    face_available=True,
                    model_hashes={"face": "a" * 64},
                    boxes=[]
                    if t == 0
                    else [
                        LandmarkRegion(
                            kind="face", x=0.1, y=0.2, width=0.2, height=0.2, confidence=0.9
                        )
                    ],
                )
                for t in times
            )

    samples = [
        {"time_us": i * 400_000, "jpeg": b"fictional-test-data", "faces": []} for i in range(64)
    ]
    result = detect_modern_batches(Service(), samples, check=lambda: None)
    assert len(calls) == 8 and all(len(call) == 8 for call in calls)
    assert len(result) == 64 and result[0] == []
    assert result[400_000][0][:2] == (0.1, 0.2)


def test_initial_selection_prefers_persistent_face_over_larger_false_positive():
    face = (0.1, 0.1, 0.2, 0.3, 0.65)
    false = (0.3, 0.35, 0.45, 0.65, 0.65)
    chosen = stable_initial_face(
        [[face, false], [(0.13, 0.1, 0.23, 0.3, 0.65)], [(0.16, 0.1, 0.26, 0.3, 0.65), false]]
    )
    assert chosen == face
