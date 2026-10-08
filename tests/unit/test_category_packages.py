from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from backend.schemas.api import ProcessingCreate
from backend.schemas.editing import EditingOptions
from workers.ai_editor.category_packages import PACKAGES, describe_packages, resolve_package
from workers.ai_editor.profiles import editing_profile
from workers.ai_editor.specialized import CaptionAgent
from workers.tasks.editorial import initial_document


@pytest.mark.parametrize("category", PACKAGES)
def test_all_packages_reach_render_document_and_keep_manual_captions(category):
    snapshot, options = resolve_package({"category":category,"overrides":{"caption_style":"Caixa","font_family":"Anton","output_format":"1:1","crop_mode":"fit_blur","duration_preset":"15_30","zoom":False,"music":False}})
    document = initial_document({"start_us":0,"end_us":20_000_000}, {**snapshot["settings"],"category_package":snapshot})
    document = CaptionAgent().configure(document, SimpleNamespace(profile=editing_profile(category,"professional"), timeline=[]), EditingOptions.model_validate(options))
    assert document["caption_style"] == "Caixa" and document["font_family"] == "Anton"
    assert document["output_format"] == "1:1" and document["crop_mode"] == "fit_blur"
    assert not options["zoom"] and not options.get("auto_music", False)
    assert snapshot["settings"]["duration_preset"] == "15_30"


def test_opt_in_and_validated_catalog_and_pipeline():
    assert "category_package" not in ProcessingCreate(video_id=uuid4()).model_dump()
    assert len(describe_packages()["packages"]) == 11
    with pytest.raises(ValidationError):
        ProcessingCreate(video_id=uuid4(),category_package={"category":"podcast"})
    with pytest.raises(ValidationError):
        resolve_package({"category":"unknown"})
    with pytest.raises(ValidationError):
        resolve_package({"category":"podcast","overrides":{"font_family":"../private"}})


def test_explicit_edit_controls_override_package_without_changing_category():
    snapshot, options = resolve_package({"category":"motivational"}, EditingOptions(category="news",intensity="natural",zoom=False,auto_music=False))
    assert options["category"] == "motivational" and options["intensity"] == "natural"
    assert not options["zoom"] and not options.get("auto_music", False)
    assert snapshot["settings"]["intensity"] == "natural"


def test_partial_manual_controls_preserve_package_recommendations_and_explicit_false():
    _, options=resolve_package({"category":"motivational"},EditingOptions(captions=False,smart_zoom=False))
    assert options["intensity"]=="dynamic" and options["auto_music"]
    assert options["smart_cut"] and not options["captions"] and not options.get("smart_zoom",False)


def test_packaged_manual_music_volume_and_ducking_are_preserved():
    from workers.ai_editor.specialized import AudioAgent
    document={"__category_package":{"category":"podcast"},"music_asset_id":str(uuid4()),"music_volume":.3,"music_ducking":False}
    configured=AudioAgent().configure(document,editing_profile("podcast","professional"))
    assert configured["music_volume"]==.3 and configured["music_ducking"] is False


def test_api_snapshots_choices_and_retry_survives_catalog_update(client,auth,project_id,mp4_header,application,monkeypatch):
    from uuid import UUID

    from backend.models import ProcessingJob
    from workers.ai_editor import category_packages

    video=client.post(f"/v1/projects/{project_id}/videos",headers=auth,files={"file":("synthetic.mp4",mp4_header,"video/mp4")},data={"authorized":"true"}).json()
    body={"video_id":video["id"],"pipeline":"clips","caption_style":"Caixa","category_package":{"category":"motivational","overrides":{"font_family":"Anton","duration_preset":"15_30"}},"auto_edit_options":{"captions":False}}
    headers=auth|{"Idempotency-Key":"package-fixture"}
    first=client.post(f"/v1/projects/{project_id}/processing-jobs",headers=headers,json=body)
    assert first.status_code==202
    with application.state.session_factory() as session:
        configuration=session.get(ProcessingJob,UUID(first.json()["id"])).configuration
        assert configuration["caption_style"]=="Caixa" and configuration["font_family"]=="Anton"
        assert configuration["category_package"]["settings"]["caption_style"]=="Caixa"
        assert configuration["auto_edit_options"]["auto_music"] and not configuration["auto_edit_options"]["captions"]
    monkeypatch.setattr(category_packages,"VERSION","category-packages-v2-test")
    second=client.post(f"/v1/projects/{project_id}/processing-jobs",headers=headers,json=body)
    assert second.status_code==202 and second.json()["id"]==first.json()["id"]
    changed=client.post(f"/v1/projects/{project_id}/processing-jobs",headers=headers,json={**body,"caption_style":"Neon"})
    assert changed.status_code==409


@pytest.mark.parametrize("override", [{"crop_mode":"auto"},{"caption_style":"Bold"},{"output_format":"9:16"},{"auto_edit_options":{"auto_music":False}}])
def test_idempotency_distinguishes_explicit_manual_defaults(client,auth,project_id,mp4_header,override):
    video=client.post(f"/v1/projects/{project_id}/videos",headers=auth,files={"file":("synthetic.mp4",mp4_header,"video/mp4")},data={"authorized":"true"}).json()
    body={"video_id":video["id"],"pipeline":"clips","category_package":{"category":"product"},"auto_edit_options":{}}
    headers=auth|{"Idempotency-Key":"package-explicit-default"}
    first=client.post(f"/v1/projects/{project_id}/processing-jobs",headers=headers,json=body)
    assert first.status_code==202
    changed=client.post(f"/v1/projects/{project_id}/processing-jobs",headers=headers,json={**body,**override})
    assert changed.status_code==409
