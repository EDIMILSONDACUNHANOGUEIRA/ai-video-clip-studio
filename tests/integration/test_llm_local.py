"""Real loopback HTTP protocol tests with fictional responses, never a real LLM."""

import json
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

import pytest

from backend.schemas.editing import EditingSuggestions
from workers.llm import LLMError, OllamaProvider, OpenAICompatibleProvider, enrich_analysis

pytestmark = pytest.mark.llm_protocol


def analysis_fixture():
    return {
        "candidates": [
            {
                "id": str(uuid4()),
                "start_us": 0,
                "end_us": 20_000_000,
                "text": "Trecho fictício sobre pipelines criado apenas para testar protocolo local.",
                "metrics": {
                    "hook": 0.5,
                    "speech": 0.5,
                    "audio": 0.5,
                    "visual": 0.5,
                    "semantic": None,
                    "standalone": 0.5,
                },
                "weights": {
                    "hook": 0.2,
                    "speech": 0.2,
                    "audio": 0.15,
                    "visual": 0.15,
                    "semantic": 0.0,
                    "standalone": 0.3,
                },
                "score": 50,
                "coverage": 1.0,
                "version": "deterministic-clip-score-v1",
                "reasons": ["Razão fictícia determinística."],
                "selected": True,
                "selection_rank": 1,
            }
        ]
    }


@contextmanager
def local_protocol_server(mode="valid"):
    received = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass  # Request bodies, prompts and responses are never logged.

        def do_POST(self):
            length = int(self.headers.get("content-length", "0"))
            if not 0 <= length <= 65536:
                self.send_error(413)
                return
            body = json.loads(self.rfile.read(length))
            received.append((self.path, body))
            if mode == "redirect":
                self.send_response(307)
                self.send_header("Location", "https://example.invalid/never-follow")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if mode == "timeout":
                time.sleep(0.2)
            if self.path == "/api/show":
                response = {"details": {"format": "gguf"}, "model_info": {"fixture": True}}
                if mode == "cloud":
                    response["remote_host"] = "https://example.invalid"
            else:
                context = json.loads(body["messages"][1]["content"])
                evaluation = (
                    {
                        "suggestions": [
                            {
                                "type": "zoom",
                                "segment_index": context["segments"][0]["segment_index"],
                                "scale": 1.08,
                                "reason": "Exemplo fictício fornecido no contexto.",
                            }
                        ]
                    }
                    if "segments" in context
                    else {
                        "evaluations": [
                            {
                                "candidate_id": "unknown"
                                if mode == "wrong_ids"
                                else candidate["candidate_id"],
                                "hook": 1.0,
                                "semantic": 1.0,
                                "coherence": 0.0,
                                "suggested_hook": "Hook fictício?",
                                "reasons": ["Justificativa fictícia de protocolo."],
                            }
                            for candidate in context["candidates"]
                        ]
                    }
                )
                content = json.dumps(evaluation)
                if self.path == "/api/chat":
                    response = {
                        "message": {"content": content},
                        "done": True,
                        "done_reason": "stop",
                    }
                else:
                    response = {
                        "choices": [{"message": {"content": content}, "finish_reason": "stop"}]
                    }
            encoded = b"x" * 131073 if mode == "oversized" else json.dumps(response).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            try:
                self.wfile.write(encoded)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", received
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.parametrize("compatible", [False, True])
def test_local_protocol_validates_schema_ids_budgets_and_keeps_proxies_unused(
    monkeypatch, compatible
):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("NO_PROXY", "")
    original = analysis_fixture()
    with local_protocol_server() as (url, received):
        provider = OpenAICompatibleProvider(url + "/v1") if compatible else OllamaProvider(url)
        after = enrich_analysis(
            original, provider=provider, model="fixture-local", timeout_seconds=3
        )
    assert after["llm"]["status"] == "APPLIED"
    assert original["candidates"][0]["score"] == 50
    assert after["candidates"][0]["score"] == 60
    assert after["candidates"][0]["metrics"]["hook"] == 0.5
    assert after["candidates"][0]["metrics"]["standalone"] == 0.5
    path, request = received[-1]
    assert path == ("/v1/chat/completions" if compatible else "/api/chat")
    assert request["stream"] is False
    assert request.get("max_tokens", request.get("options", {}).get("num_predict")) == 1024
    if not compatible:
        assert received[0][0] == "/api/show"
        assert "messages" not in received[0][1]


@pytest.mark.parametrize(
    "mode,code",
    [
        ("redirect", "LLM_REDIRECT_BLOCKED"),
        ("oversized", "LLM_RESPONSE_LIMIT"),
        ("wrong_ids", "LLM_CANDIDATE_IDS_INVALID"),
        ("cloud", "LLM_CLOUD_DISABLED"),
    ],
)
def test_invalid_local_protocol_returns_complete_original_scores(mode, code):
    original = analysis_fixture()
    with local_protocol_server(mode) as (url, received):
        after = enrich_analysis(
            original, provider=OllamaProvider(url), model="fixture-local", timeout_seconds=3
        )
    assert after["candidates"] == original["candidates"]
    assert after["llm"]["code"] == code
    if mode in {"cloud", "redirect"}:
        assert len(received) == 1 and received[0][0] == "/api/show"
        assert "messages" not in received[0][1]


def test_real_loopback_timeout_is_bounded_and_preserves_fallback():
    original = analysis_fixture()
    with local_protocol_server("timeout") as (url, received):
        before = time.monotonic()
        after = enrich_analysis(
            original, provider=OllamaProvider(url), model="fixture-local", timeout_seconds=0.05
        )
        assert time.monotonic() - before < 0.5
    assert after["candidates"] == original["candidates"]
    assert after["llm"]["code"] == "LLM_TIMEOUT"


@pytest.mark.parametrize("compatible", [False, True])
def test_structured_editor_reuses_local_protocol_with_its_schema(compatible, monkeypatch):
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:1")
    with local_protocol_server() as (url, received):
        provider = OpenAICompatibleProvider(url + "/v1") if compatible else OllamaProvider(url)
        response = provider.generate_structured_output(
            {
                "category": "educational",
                "segments": [{"segment_index": 0, "text": "Exemplo fictício."}],
            },
            schema=EditingSuggestions,
            model="fixture-local",
            timeout_seconds=3,
        )
    assert response.suggestions[0].segment_index == 0
    _, request = received[-1]
    schema = (
        request["response_format"]["json_schema"]["schema"] if compatible else request["format"]
    )
    assert "suggestions" in schema["properties"] and "evaluations" not in schema["properties"]
    assert "Never return commands" in request["messages"][0]["content"]
    assert request["stream"] is False


@pytest.mark.parametrize(
    "mode,code",
    [
        ("cloud", "LLM_CLOUD_DISABLED"),
        ("redirect", "LLM_REDIRECT_BLOCKED"),
        ("timeout", "LLM_TIMEOUT"),
        ("oversized", "LLM_RESPONSE_LIMIT"),
    ],
)
def test_structured_editor_preserves_transport_protections(mode, code):
    with local_protocol_server(mode) as (url, received):
        with pytest.raises(LLMError) as error:
            OllamaProvider(url).generate_structured_output(
                {"segments": [{"segment_index": 0, "text": "Fictício."}]},
                schema=EditingSuggestions,
                model="fixture-local",
                timeout_seconds=0.05 if mode == "timeout" else 3,
            )
        assert error.value.code == code
    if mode in {"cloud", "redirect"}:
        assert len(received) == 1 and "messages" not in received[0][1]


def test_editor_cpu_budget_is_sent_without_changing_default_scoring_budget():
    with local_protocol_server() as (url, received):
        edited = OllamaProvider(url, output_tokens=256, cpu_threads=2).generate_structured_output(
            {
                "segments": [{"segment_index": 0, "text": "Conteúdo fictício."}],
                "response_budget": {"max_suggestions": 2, "max_reason_characters": 80},
            },
            schema=EditingSuggestions,
            model="fixture-local",
            timeout_seconds=3,
        )
        assert edited.suggestions[0].segment_index == 0
        options = received[-1][1]["options"]
        assert options == {"temperature": 0, "num_predict": 256, "num_ctx": 16384, "num_thread": 2}
        original = analysis_fixture()
        result = enrich_analysis(
            original, provider=OllamaProvider(url), model="fixture-local", timeout_seconds=3
        )
        assert result["llm"]["status"] == "APPLIED"
        assert received[-1][1]["options"]["num_predict"] == 1024
        assert "num_thread" not in received[-1][1]["options"]


@pytest.mark.parametrize(
    "options",
    [{"output_tokens": True}, {"output_tokens": 4096}, {"cpu_threads": 0}, {"cpu_threads": True}],
)
def test_editor_budget_rejects_invalid_settings_before_network(options):
    with pytest.raises(LLMError) as error:
        OllamaProvider("http://127.0.0.1:1", **options)
    assert error.value.code == "LLM_CONFIGURATION_INVALID"


def test_editor_grammar_restricts_zoom_to_valid_source_indices_and_profile():
    grammar = OllamaProvider._editor_format(
        {
            "segments": [
                {
                    "segment_index": 3,
                    "words": [
                        {"word_index": 1, "aligned": True},
                        {"word_index": 2, "aligned": False},
                    ],
                }
            ],
            "profile": {"max_zoom_scale": 1.08},
            "options": {"zoom": True, "caption_emphasis": True},
        },
        EditingSuggestions,
    )
    definitions = grammar["$defs"]
    assert definitions["SuggestedZoom"]["properties"]["scale"]["enum"] == [1.03, 1.05, 1.08]
    assert definitions["SuggestedZoom"]["properties"]["segment_index"]["enum"] == [3]
    assert definitions["SuggestedEmphasis"]["properties"]["word_index"]["enum"] == [1]
    assert grammar["properties"]["suggestions"]["maxItems"] == 2
    assert (
        "enum"
        not in EditingSuggestions.model_json_schema()["$defs"]["SuggestedZoom"]["properties"][
            "scale"
        ]
    )
