import json
from types import SimpleNamespace

import pytest

from brief.llm import LLMHandoffRequired, LLMOutputInvalid, LLMRequest
from brief.llm.anthropic_api import AnthropicLLM
from brief.llm.handoff import HandoffLLM
from brief.prompts import schemas

REQ = LLMRequest("triage", "system text", '{"x": 1}', schemas.TRIAGE)
GOOD = {"selected": [{"id": "c1", "reason": "r"}], "hiring": []}


def test_handoff_writes_request_then_reads_answer(tmp_path):
    llm = HandoffLLM(str(tmp_path))
    with pytest.raises(LLMHandoffRequired) as e:
        llm.complete_json(REQ)
    md = open(e.value.request_path).read()
    assert "system text" in md and '{"x": 1}' in md and e.value.response_path in md
    assert json.load(open(tmp_path / "triage.request.json"))["schema"] == schemas.TRIAGE
    (tmp_path / "triage.response.json").write_text(json.dumps(GOOD))
    assert llm.complete_json(REQ).data == GOOD


def test_handoff_rejects_answer_that_breaks_the_schema(tmp_path):
    (tmp_path / "triage.response.json").write_text(json.dumps({"selected": [{"id": "c1"}], "hiring": []}))
    with pytest.raises(LLMOutputInvalid, match="selected/0"):
        HandoffLLM(str(tmp_path)).complete_json(REQ)


class FakeClient:
    def __init__(self, text="", stop="end_turn"):
        self.kwargs = None
        self.response = SimpleNamespace(
            stop_reason=stop, stop_details=None, model="claude-test",
            content=[SimpleNamespace(type="thinking"), SimpleNamespace(type="text", text=text)],
            usage=SimpleNamespace(input_tokens=1200, output_tokens=300))
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.kwargs = kwargs
        return self.response


def test_api_adapter_sends_schema_and_reports_usage():
    client = FakeClient(json.dumps(GOOD))
    res = AnthropicLLM(client=client, model="claude-opus-5-5", effort="low").complete_json(REQ)
    assert res.data == GOOD
    assert res.usage == {"adapter": "anthropic", "prompt_version": "", "model": "claude-test",
                         "input_tokens": 1200, "output_tokens": 300}
    k = client.kwargs
    assert k["model"] == "claude-opus-5-5" and k["system"] == "system text"
    assert k["output_config"] == {"effort": "low", "format": {"type": "json_schema", "schema": schemas.TRIAGE}}
    assert k["messages"] == [{"role": "user", "content": '{"x": 1}'}]
    assert k["fallbacks"] == "default" and k["betas"] == ["server-side-fallback-2026-07-01"]


def test_api_adapter_model_from_env(monkeypatch):
    monkeypatch.setenv("BRIEF_MODEL", "claude-sonnet-5-5")
    monkeypatch.setenv("BRIEF_EFFORT", "medium")
    llm = AnthropicLLM(client=FakeClient(json.dumps(GOOD)))
    assert (llm.model, llm.effort) == ("claude-sonnet-5-5", "medium")


@pytest.mark.parametrize("text,stop,match", [
    ("", "refusal", "refused"),
    ("{", "max_tokens", "max_tokens"),
    ("not json", "end_turn", "not JSON"),
    (json.dumps({"selected": "x", "hiring": []}), "end_turn", "schema"),
])
def test_api_adapter_errors(text, stop, match):
    with pytest.raises(LLMOutputInvalid, match=match):
        AnthropicLLM(client=FakeClient(text, stop)).complete_json(REQ)


# ---------------- Gemini adapter ----------------

from brief.cli import api_provider  # noqa: E402
from brief.llm.gemini_api import GeminiLLM  # noqa: E402


class GeminiError(Exception):
    def __init__(self, code):
        super().__init__(f"HTTP {code}")
        self.code = code


class FakeGemini:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)   # per call: an exception to raise or (text, finish_reason)
        self.calls = []
        self.models = SimpleNamespace(generate_content=self._generate)

    def _generate(self, model, contents, config):
        self.calls.append((model, contents, config))
        out = self.outcomes.pop(0)
        if isinstance(out, Exception):
            raise out
        text, finish = out
        return SimpleNamespace(text=text, candidates=[SimpleNamespace(finish_reason=finish)],
                               usage_metadata=SimpleNamespace(prompt_token_count=900, candidates_token_count=200,
                                                              thoughts_token_count=50))


def test_gemini_sends_schema_and_reports_usage():
    client = FakeGemini([(json.dumps(GOOD), "STOP")])
    res = GeminiLLM(client=client, models=["gemini-a"]).complete_json(REQ)
    assert res.data == GOOD
    assert res.usage == {"adapter": "gemini", "prompt_version": "", "model": "gemini-a",
                         "input_tokens": 900, "output_tokens": 250, "thinking_tokens": 50, "cached_input_tokens": 0}
    model, contents, config = client.calls[0]
    assert (model, contents) == ("gemini-a", '{"x": 1}')
    assert config["system_instruction"] == "system text" and config["response_json_schema"] == schemas.TRIAGE
    assert config["response_mime_type"] == "application/json"


def test_gemini_falls_back_to_next_model_on_quota_or_missing_model():
    client = FakeGemini([GeminiError(429), GeminiError(404), (json.dumps(GOOD), "STOP")])
    res = GeminiLLM(client=client, models=["a", "b", "c"]).complete_json(REQ)
    assert res.usage["model"] == "c" and [c[0] for c in client.calls] == ["a", "b", "c"]


def test_gemini_errors():
    with pytest.raises(LLMOutputInvalid, match="every Gemini model failed"):
        GeminiLLM(client=FakeGemini([GeminiError(503)]), models=["a"]).complete_json(REQ)
    with pytest.raises(GeminiError):  # a bad key is not retried on other models
        GeminiLLM(client=FakeGemini([GeminiError(401)]), models=["a", "b"]).complete_json(REQ)
    with pytest.raises(LLMOutputInvalid, match="max_output_tokens"):
        GeminiLLM(client=FakeGemini([("{", "FinishReason.MAX_TOKENS")]), models=["a"]).complete_json(REQ)
    with pytest.raises(LLMOutputInvalid, match="blocked"):
        GeminiLLM(client=FakeGemini([("", "SAFETY")]), models=["a"]).complete_json(REQ)
    with pytest.raises(LLMOutputInvalid, match="schema"):
        GeminiLLM(client=FakeGemini([(json.dumps({"selected": 1, "hiring": []}), "STOP")]), models=["a"]).complete_json(REQ)


def test_gemini_models_from_env(monkeypatch):
    monkeypatch.setenv("BRIEF_GEMINI_MODELS", "m1, m2")
    assert GeminiLLM(client=FakeGemini([])).models == ["m1", "m2"]


def test_api_provider_follows_the_key():
    assert api_provider({"ANTHROPIC_API_KEY": "k", "GEMINI_API_KEY": "g"}) == "anthropic"
    assert api_provider({"ANTHROPIC_API_KEY": "", "GEMINI_API_KEY": "g"}) == "gemini"
    assert api_provider({"GEMINI_API_KEY": "g", "BRIEF_LLM_PROVIDER": "anthropic"}) == "gemini"  # no Claude key
    with pytest.raises(SystemExit):
        api_provider({})


def test_placeholder_keys_do_not_count():
    from brief.cli import api_providers, key_is_set
    for v in ("", "UNSET", "unset", "placeholder-set-out-of-band", "changeme", None, "  "):
        assert not key_is_set(v), v
    assert key_is_set("sk-ant-real") and key_is_set("AIzaReal")
    # the cloud case: Claude key still a placeholder -> Gemini; store the Claude key -> Claude first, Gemini reserve
    assert api_providers({"ANTHROPIC_API_KEY": "placeholder-set-out-of-band", "GEMINI_API_KEY": "g"}) == ["gemini"]
    assert api_providers({"ANTHROPIC_API_KEY": "sk-ant-real", "GEMINI_API_KEY": "g"}) == ["anthropic", "gemini"]
    assert api_providers({"ANTHROPIC_API_KEY": "sk-ant-real", "GEMINI_API_KEY": "UNSET"}) == ["anthropic"]
    assert api_providers({"ANTHROPIC_API_KEY": "a", "GEMINI_API_KEY": "g", "BRIEF_LLM_PROVIDER": "gemini"}) == ["gemini", "anthropic"]
    with pytest.raises(SystemExit):
        api_providers({"ANTHROPIC_API_KEY": "UNSET", "GEMINI_API_KEY": "placeholder-x"})


def test_fallback_llm_uses_the_next_provider_and_records_the_failure():
    from brief.llm import LLMResult
    from brief.llm.fallback import FallbackLLM

    class Boom:
        def complete_json(self, req):
            raise RuntimeError("401 invalid key")

    class Fine:
        def complete_json(self, req):
            return LLMResult(GOOD, {"adapter": "gemini"})

    res = FallbackLLM([("anthropic", Boom()), ("gemini", Fine())]).complete_json(REQ)
    assert res.data == GOOD and res.usage["adapter"] == "gemini"
    assert res.usage["failed_providers"][0]["provider"] == "anthropic"
    assert "failed_providers" not in FallbackLLM([("gemini", Fine())]).complete_json(REQ).usage
    with pytest.raises(LLMOutputInvalid, match="every model provider failed"):
        FallbackLLM([("anthropic", Boom())]).complete_json(REQ)
    with pytest.raises(ValueError):
        FallbackLLM([])


def test_gemini_default_model_order(monkeypatch):
    monkeypatch.delenv("BRIEF_GEMINI_MODELS", raising=False)
    assert GeminiLLM(client=FakeGemini([])).models == [
        "gemini-4-argon", "gemini-4-neon", "gemini-3.1-pro-preview", "gemini-3.8-flash"]
