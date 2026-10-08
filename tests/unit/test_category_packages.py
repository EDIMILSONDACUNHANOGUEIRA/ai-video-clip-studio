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
