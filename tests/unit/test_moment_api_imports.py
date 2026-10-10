"""The API can validate moments without importing worker media/model packages."""

import subprocess
import sys
from pathlib import Path


def test_api_and_moment_review_contract_import_without_numpy_or_pillow():
    code = """
import sys
sys.modules['numpy'] = None
sys.modules['PIL'] = None
import backend.api.main
from backend.schemas.moments import MomentTimeline
from workers.ai_editor.compiler import CompiledEdit
from workers.ai_editor.reviewer import ReviewerAgent
from workers.rendering.moment_timing import temporal_map, project_output_intervals
timeline = MomentTimeline(duration_us=1000000, items=[{
    'name': 'slow_replay', 'start_us': 200000, 'end_us': 400000,
    'evidence': ['fictitious_contract_test'],
}])
mapping = temporal_map(timeline)
assert mapping['output_duration_us'] == 1400000
assert project_output_intervals(mapping, 200000, 400000) == [
    (200000, 400000), (400000, 800000),
]
assert 'workers.rendering.moments' not in sys.modules
assert 'workers.advanced.interpolation' not in sys.modules
assert 'workers.advanced.audio.enhancement' not in sys.modules
print('ok')
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0 and result.stdout.strip() == "ok", result.stderr[-2000:]
