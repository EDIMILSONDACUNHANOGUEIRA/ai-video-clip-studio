"""Privacy and strict opt-in controls, independent of optional model availability."""
import pytest
from pydantic import ValidationError

from backend.schemas.api import RevisionDocument


def test_professional_config_requires_auth_and_never_returns_private_paths(client, auth, settings):
    settings.deepfilter_binary_path = "C:/private/example.exe"
    settings.pyannote_model_directory = "C:/private/weights"
    assert client.get("/v1/advanced/runtime").status_code == 401
    response = client.get("/v1/advanced/runtime", headers=auth)
    assert response.status_code == 200
    data = response.json()
    assert data["scope"] == "configuration_only"
    assert data["features"]["speaker_analysis"]["configured"] is False
    assert "C:/private" not in response.text
    assert settings.local_api_token.get_secret_value() not in response.text


def test_legacy_revision_serialization_does_not_gain_an_advanced_key():
    value = RevisionDocument(expected_revision=1, start_us=1, end_us=1_000_001)
    assert "advanced" not in value.model_dump()
    assert "advanced" not in value.model_dump_json()


@pytest.mark.parametrize("advanced", [
    {"segment_subject": True},
    {"segment_subject": True, "subject_region": {"x": 0.9, "y": 0, "width": 0.2, "height": 0.5}},
    {"color": {"config_path": "../private.ocio"}},
    {"executable": "external"},
])
def test_professional_controls_reject_paths_commands_and_unbounded_regions(advanced):
    with pytest.raises(ValidationError):
        RevisionDocument(expected_revision=1, start_us=1, end_us=1_000_001, advanced=advanced)
