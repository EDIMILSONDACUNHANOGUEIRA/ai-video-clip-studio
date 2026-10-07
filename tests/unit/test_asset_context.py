from test_ai_editor import context

from backend.schemas.editing import SourceSegment
from workers.ai_editor.asset_agents import BrollAgent


def test_local_broll_suggestion_exposes_only_curated_query_and_source_evidence():
    source = context()
    source = source.model_copy(
        update={
            "segments": [
                SourceSegment(
                    start_us=0,
                    end_us=2_000_000,
                    text="A empresa fictícia PRIVADO possui milhares de servidores no data center.",
                )
            ]
        }
    )
    result = BrollAgent().suggest(source)
    assert result["external_requests"] == 0 and not result["automatic_placement"]
    assert result["suggestions"][0]["query"] == "modern data center servers"
    assert result["suggestions"][0]["start_us"] == 0
    assert "PRIVADO" not in str(result) and "empresa fictícia" not in str(result)


def test_unrelated_speech_does_not_receive_arbitrary_broll():
    source = context().model_copy(
        update={
            "segments": [
                SourceSegment(start_us=0, end_us=2_000_000, text="Estou encerrando por aqui.")
            ]
        }
    )
    assert BrollAgent().suggest(source)["suggestions"] == []
