import json
from types import SimpleNamespace

import pytest

from brief.llm import LLMOutputInvalid, LLMRequest
from brief.llm.anthropic_api import AnthropicLLM
from brief.prompts import schemas

REQ = LLMRequest("triage", "system text", '{"x": 1}', schemas.TRIAGE)
GOOD = {"selected": [{"id": "c1", "reason": "r"}], "hiring": []}


class ApiError(Exception):
    """Shaped like the SDK's APIStatusError: the adapter only reads status_code."""

    def __init__(self, status_code):
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code


class FakeClient:
    """Answers every request with one response, after raising the queued errors (one per request)."""

    def __init__(self, text="", stop="end_turn", errors=()):
        self.kwargs, self.calls, self.errors = None, [], list(errors)
        self.response = SimpleNamespace(
            stop_reason=stop, stop_details=None, model="claude-test",
            content=[SimpleNamespace(type="thinking"), SimpleNamespace(type="text", text=text)],
            usage=SimpleNamespace(input_tokens=1200, output_tokens=300))
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.kwargs = kwargs
        self.calls.append(kwargs["model"])
        if self.errors:
            raise self.errors.pop(0)
        return self.response


def test_api_adapter_sends_schema_and_reports_usage():
    client = FakeClient(json.dumps(GOOD))
    res = AnthropicLLM(client=client, models=["claude-opus-5-5"], effort="low").complete_json(REQ)
    assert res.data == GOOD
    assert res.usage == {"adapter": "anthropic", "prompt_version": "", "model": "claude-test",
                         "input_tokens": 1200, "output_tokens": 300}
    k = client.kwargs
    assert k["model"] == "claude-opus-5-5" and k["system"] == "system text"
    assert k["output_config"] == {"effort": "low", "format": {"type": "json_schema", "schema": schemas.TRIAGE}}
    assert k["messages"] == [{"role": "user", "content": '{"x": 1}'}]
    assert k["fallbacks"] == "default" and k["betas"] == ["server-side-fallback-2026-07-01"]


def test_api_adapter_models_from_env_and_default_order(monkeypatch):
    monkeypatch.setenv("BRIEF_MODELS", "claude-sonnet-5-5, claude-haiku-5-5")
    monkeypatch.setenv("BRIEF_EFFORT", "medium")
    llm = AnthropicLLM(client=FakeClient(json.dumps(GOOD)))
    assert (llm.models, llm.effort) == (["claude-sonnet-5-5", "claude-haiku-5-5"], "medium")
    monkeypatch.delenv("BRIEF_MODELS")
    assert AnthropicLLM(client=FakeClient()).models == ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"]


def test_api_adapter_falls_back_to_the_next_model_and_records_it():
    client = FakeClient(json.dumps(GOOD), errors=[ApiError(429), ApiError(529)])
    client.response.model = None    # the report then names the model that was asked
    res = AnthropicLLM(client=client, models=["a", "b", "claude-haiku-5-5"]).complete_json(REQ)
    assert client.calls == ["a", "b", "claude-haiku-5-5"] and res.usage["model"] == "claude-haiku-5-5"
    assert res.usage["failed_models"] == [{"model": "a", "error": "429"}, {"model": "b", "error": "529"}]
    # Haiku has no server-side fallback, so the parameter is left out of its request
    assert "fallbacks" not in client.kwargs and "betas" not in client.kwargs


def test_api_adapter_stops_when_every_model_fails_or_the_request_is_rejected():
    with pytest.raises(LLMOutputInvalid, match="every Claude model failed"):
        AnthropicLLM(client=FakeClient(errors=[ApiError(503)]), models=["a"]).complete_json(REQ)
    client = FakeClient(errors=[ApiError(401)])
    with pytest.raises(ApiError):   # a bad key is not retried on other models
        AnthropicLLM(client=client, models=["a", "b"]).complete_json(REQ)
    assert client.calls == ["a"]


class APIConnectionError(Exception):
    """Same name as the SDK's connection error; the adapter matches the class and its subclasses."""


class APITimeoutError(APIConnectionError):
    pass


@pytest.mark.parametrize("error", [APITimeoutError(), APIConnectionError(), TimeoutError(), ConnectionResetError()])
def test_api_adapter_moves_on_when_a_model_cannot_be_reached(error):
    client = FakeClient(json.dumps(GOOD), errors=[error])
    res = AnthropicLLM(client=client, models=["a", "b"]).complete_json(REQ)
    assert client.calls == ["a", "b"] and res.usage["failed_models"][0]["model"] == "a"


def test_the_sdk_timeout_error_counts_as_unreachable():
    anthropic = pytest.importorskip("anthropic")
    import httpx2
    error = anthropic.APITimeoutError(request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages"))
    client = FakeClient(json.dumps(GOOD), errors=[error])
    assert AnthropicLLM(client=client, models=["a", "b"]).complete_json(REQ).usage["model"] == "claude-test"
    assert client.calls == ["a", "b"]


def test_the_real_client_has_a_bounded_timeout_and_no_hidden_retries(monkeypatch):
    anthropic = pytest.importorskip("anthropic")
    from brief.llm.anthropic_api import REQUEST_TIMEOUT
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fixture-key")
    client = AnthropicLLM().client
    assert isinstance(client, anthropic.Anthropic) and client.max_retries == 0
    assert client.timeout == REQUEST_TIMEOUT
    # three unreachable models for each of the two model steps still fit into the cloud run limit
    from brief.cli import DEFAULT_MAX_SECONDS_CLOUD
    assert 2 * 3 * REQUEST_TIMEOUT < DEFAULT_MAX_SECONDS_CLOUD


def test_model_list_settings_are_checked(monkeypatch):
    from brief.llm.anthropic_api import configured_models
    assert configured_models({"BRIEF_MODELS": " a , b "}) == ["a", "b"]
    with pytest.raises(SystemExit, match="names no model"):
        configured_models({"BRIEF_MODELS": " , "})
    with pytest.raises(SystemExit, match="replaced by BRIEF_MODELS"):
        configured_models({"BRIEF_MODEL": "claude-haiku-5-5"})


@pytest.mark.parametrize("text,stop,match", [
    ("", "refusal", "refused"),
    ("{", "max_tokens", "max_tokens"),
    ("not json", "end_turn", "not JSON"),
    (json.dumps({"selected": "x", "hiring": []}), "end_turn", "schema"),
])
def test_api_adapter_errors(text, stop, match):
    with pytest.raises(LLMOutputInvalid, match=match):
        AnthropicLLM(client=FakeClient(text, stop)).complete_json(REQ)


# ---------------- provider selection ----------------

from brief.cli import api_provider, key_is_set  # noqa: E402


def test_api_provider_needs_a_real_claude_key():
    assert api_provider({"ANTHROPIC_API_KEY": "sk-ant-real"}) == "anthropic"
    for env in ({}, {"ANTHROPIC_API_KEY": "UNSET"}, {"ANTHROPIC_API_KEY": "placeholder-set-out-of-band"},
                {"GEMINI_API_KEY": "leftover"}):   # a leftover Gemini key is never used
        with pytest.raises(SystemExit):
            api_provider(env)


def test_placeholder_keys_do_not_count():
    for v in ("", "UNSET", "unset", "placeholder-set-out-of-band", "changeme", None, "  "):
        assert not key_is_set(v), v
    assert key_is_set("sk-ant-real")
