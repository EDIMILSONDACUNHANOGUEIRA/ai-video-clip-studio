"""Actual caption pixels move while manual placement and source bytes are preserved.

Subject boxes are explicit fictitious evidence; this is not a MediaPipe accuracy test.
"""
import hashlib

import pytest
import test_clips_real as real

from workers.rendering.clips import ClipRenderer

pytestmark = pytest.mark.real_media
runner = real.runner


def evidence():
    return {"face_detection_available":True, "frames":[dict(time_us=0,
        reasons=["boundary"], brightness=0,sha256="a"*64,
        faces=[dict(x=0.45,y=0.75,width=0.1,height=0.18)])]}


def test_subject_layout_changes_actual_caption_pixels_and_preserves_manual_position(runner,tmp_path):
    source = real._fixture(runner,tmp_path/"source.mp4")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    renderer = ClipRenderer(runner)
    arguments = dict(start_us=0,end_us=2_000_000,crop={"mode":"center"},
        words=[dict(start_us=100_000,end_us=1_800_000,text="TESTE",timestamp_source="asr_word")],
        style={"preset":"Minimal","font_size":90})
    control = renderer.render_clip(source,tmp_path/"control.mp4",**arguments)
    subject = renderer.render_clip(source,tmp_path/"subject.mp4",subject_visual=evidence(),**arguments)
    manual = renderer.render_clip(source,tmp_path/"manual.mp4",subject_visual=evidence(),
        **{**arguments,"style":{"preset":"Minimal","font_size":90,"y":0.3}})
    assert "subject_layout" not in control
    assert subject["subject_layout"]["changed"]
    assert subject["subject_layout"]["reason"] == "sampled_safe_position"
    assert manual["subject_layout"]["reason"] == "manual_position_preserved"
    assert not manual["subject_layout"]["changed"]
    np = pytest.importorskip("numpy")
    centers = []
    for output in (control,subject,manual):
        frame = real._frame(runner,output["path"],0.7)
        white = np.all(frame > 180,axis=2)
        ys,_ = np.where(white)
        assert len(ys) > 40
        centers.append(float(np.median(ys)))
        runner.decode(output["path"])
    assert centers[0] - centers[1] > 80
    assert centers[1] - centers[2] > 45
    assert hashlib.sha256(source.read_bytes()).hexdigest() == digest
