"""Langfuse observability with a fake client: nothing leaves the test.

Covers the off switch, the trace of a full fake pipeline run (names, tags, usage numbers, scores),
content capture on and off, SDK failures, the flush on every exit path of the CLI, and the trace
link in report.json and in the Slack notice."""
import json
import time
from types import SimpleNamespace

import pytest

from brief import cli, notify, observe, pipeline
from brief.llm import LLMOutputInvalid, LLMRequest, LLMResult
from brief.llm.anthropic_api import AnthropicLLM
from brief.llm.gemini_api import GeminiLLM
from brief.llm.handoff import HandoffLLM
from brief.prompts import schemas

from .test_cloud_run import DAY, body, wired  # noqa: F401 - `wired` is a fixture
from .test_llm import GOOD, FakeClient, FakeGemini, GeminiError
from .test_pipeline import N, ScriptedLLM, make_cfg

TRACE_ID = "0af7651916cd43dd8448eb211c80319c"
TRACE_URL = f"https://cloud.langfuse.com/project/p1/traces/{TRACE_ID}"
KEYS = {"LANGFUSE_PUBLIC_KEY": "pk-lf-test", "LANGFUSE_SECRET_KEY": "sk-lf-test"}


class FakeObservation:
    trace_id = TRACE_ID

    def __init__(self, **kwargs):
        self.kwargs, self.updates, self.children, self.scores, self.ended = kwargs, [], [], [], 0

    def start_observation(self, **kwargs):
        child = FakeObservation(**kwargs)
        self.children.append(child)
        return child

    def update(self, **kwargs):
        self.updates.append(kwargs)

    def score_trace(self, **kwargs):
        self.scores.append(kwargs)

    def end(self):
        self.ended += 1

    # what the observation finally holds: creation arguments overlaid by every update
    @property
    def state(self):
        merged = dict(self.kwargs)
        for u in self.updates:
            merged.update(u)
        return merged

    def child(self, name):
        return next(c for c in self.children if c.kwargs["name"] == name)


class FakeLangfuse:
    def __init__(self, url=TRACE_URL):
        self.roots, self.shutdowns, self.url, self.propagated = [], 0, url, []

    def start_observation(self, **kwargs):
        self.roots.append(FakeObservation(**kwargs))
        return self.roots[-1]

    def get_trace_url(self, *, trace_id=None):
        return self.url

    def shutdown(self):
        self.shutdowns += 1

    def propagate(self, **kwargs):
        client = self

        class Scope:
            def __enter__(self):
                client.propagated.append({**kwargs, "open": True})

            def __exit__(self, *exc):
                client.propagated[-1]["open"] = False

        return Scope()


def observer(client=None, **kw):
    client = client or FakeLangfuse()
    return observe.Observer(client, propagate=client.propagate, **kw)


class GeminiLikeLLM(ScriptedLLM):
    """The scripted model with the usage record of the Gemini adapter."""

    def complete_json(self, req):
        res = super().complete_json(req)
        res.usage = {"adapter": "gemini", "prompt_version": req.version, "model": "gemini-test",
                     "input_tokens": 900, "output_tokens": 250, "thinking_tokens": 50, "cached_input_tokens": 100}
        if req.task == "compose":
            res.usage["failed_providers"] = [{"provider": "anthropic", "error": "RuntimeError: 401"}]
            res.usage["failed_models"] = [{"model": "gemini-busy", "code": 429}]
        return res


def traced_cfg(tmp_path, now, llm=None, client=None, **kw):
    cfg = make_cfg(tmp_path, now, llm or GeminiLikeLLM(), **{k: kw.pop(k) for k in ("mailer", "dry_run") if k in kw})
    cfg.observer = observer(client, **kw)
    return cfg, cfg.observer.client


# ---------------- off by default ----------------

def test_disabled_without_both_keys():
    def never(**kw):
        raise AssertionError("the SDK must not be touched without keys")

    for env in ({}, {"LANGFUSE_PUBLIC_KEY": "pk"}, {"LANGFUSE_SECRET_KEY": "sk"},
                {"LANGFUSE_PUBLIC_KEY": " ", "LANGFUSE_SECRET_KEY": "sk"}):
        assert not observe.from_env(env, client_factory=never).enabled
    placeholders = {"LANGFUSE_PUBLIC_KEY": "UNSET", "LANGFUSE_SECRET_KEY": "placeholder-set-out-of-band"}
    assert not observe.from_env(placeholders, is_set=cli.key_is_set, client_factory=never).enabled
    assert not pipeline.Config(run_dir="x", to="", now=None, llm=None, mailer=None).observer.enabled


def test_noop_observer_does_nothing_and_the_report_has_no_trace(tmp_path, now):
    trace = observe.Observer().start_run(run_date=DAY, tags=["ai-brief"])
    assert trace.id is None and trace.finish({"accepted": 1}) is None
    with trace.span("collect") as sp, trace.model_call(LLMRequest("triage", "s", "u", {})) as call:
        sp.update(output={"n": 1})
        call.record(LLMResult({}, {}))
    trace.score("x", 1)
    observe.Observer().shutdown()
    report = pipeline.run(make_cfg(tmp_path, now, ScriptedLLM()))
    assert "trace" not in report


def test_from_env_builds_the_client_from_the_environment():
    seen = {}

    def factory(**kw):
        seen.update(kw)
        return FakeLangfuse()

    obs = observe.from_env({**KEYS, "GITHUB_SHA": "abc123"}, client_factory=factory)
    assert obs.enabled and obs.capture_content and obs.release == "abc123"
    assert seen == {"public_key": "pk-lf-test", "secret_key": "sk-lf-test",
                    "base_url": "https://cloud.langfuse.com", "release": "abc123"}
    obs = observe.from_env({**KEYS, "LANGFUSE_BASE_URL": "https://us.cloud.langfuse.com",
                            "LANGFUSE_CAPTURE_CONTENT": "False", "BRIEF_RELEASE": "img-7"}, client_factory=factory)
    assert seen["base_url"] == "https://us.cloud.langfuse.com" and not obs.capture_content and obs.release == "img-7"
    assert observe.from_env({**KEYS, "LANGFUSE_CAPTURE_CONTENT": ""}, client_factory=factory).capture_content


def test_broken_or_missing_sdk_disables_observability(monkeypatch, capsys):
    def broken(**kw):
        raise ImportError("No module named 'langfuse'")

    assert not observe.from_env(KEYS, client_factory=broken).enabled
    monkeypatch.setattr(observe, "from_env", lambda **kw: 1 / 0)
    assert not cli.make_observer().enabled
    assert "observer_error" in capsys.readouterr().err


# ---------------- the trace of a full run ----------------

def test_full_run_is_one_trace_with_stage_spans_generations_and_scores(tmp_path, now):
    cfg, client = traced_cfg(tmp_path, now, release="abc123")
    report = pipeline.run(cfg)
    assert len(client.roots) == 1
    root = client.roots[0]
    assert root.kwargs["name"] == "ai-brief-run" and root.kwargs["as_type"] == "span" and root.ended == 1
    scope = client.propagated[0]
    assert scope["trace_name"] == "ai-brief-run" and scope["tags"] == ["ai-brief", "local"]
    assert scope["session_id"] == f"ai-brief-{DAY}" and scope["open"] is False
    assert scope["metadata"] == {"run_date": DAY, "prompt_triage": report["prompt_versions"]["triage"],
                                 "prompt_compose": report["prompt_versions"]["compose"], "dry_run": "False",
                                 "release": "abc123"}

    assert [(c.kwargs["name"], c.kwargs["as_type"]) for c in root.children] == [
        ("collect", "span"), ("triage", "generation"), ("deep-read", "span"), ("compose", "generation"),
        ("assemble", "span"), ("render-validate", "span"), ("deliver", "span")]
    assert all(c.ended == 1 for c in root.children)
    assert root.child("collect").state["output"] == {
        "collected": N, "shortlisted": N, "hiring_candidates": 0, "sources": 2, "sources_failed": 1}
    assert root.child("collect").state["metadata"] == {"cached": False}
    assert root.child("deep-read").state["output"] == {
        "pages_read": N, "pages_ok": N, "official_originals": 0, "unknown_ids": 0}
    assert root.child("assemble").state["output"] == {
        "stories_accepted": N, "dropped_by_code": 0, "dropped_reasons": {}, "rejected_by_model": 0, "thumbnails": 0}
    assert root.child("render-validate").state["output"] == {
        "validation_ok": True, "errors": [], "warnings": len(report["validation"]["warnings"])}
    assert root.child("deliver").state["output"] == {"status": "ready", "transport": "outbox"}

    triage = root.child("triage").state
    assert triage["model"] == "gemini-test"
    assert triage["usage_details"] == {"input": 800, "input_cached_tokens": 100, "output": 200,
                                       "output_reasoning_tokens": 50}
    assert triage["metadata"] == {"adapter": "gemini", "prompt_version": report["prompt_versions"]["triage"]}
    compose = root.child("compose").state
    assert compose["metadata"]["failed_providers"] == [{"provider": "anthropic", "error": "RuntimeError: 401"}]
    assert compose["metadata"]["failed_models"] == [{"model": "gemini-busy", "code": 429}]

    assert {s["name"]: s["value"] for s in root.scores} == {
        "stories_accepted": float(N), "dropped_by_code": 0.0, "rejected_by_model": 0.0, "validation_ok": 1.0}
    assert all(s["data_type"] == "NUMERIC" for s in root.scores)
    assert root.state["output"] == {"status": "ready", "collected": N, "shortlisted": N, "read_in_full": N,
                                    "accepted": N, "rejected_by_model": 0, "thumbnails": 0, "dropped_by_code": 0,
                                    "validation_ok": True}
    assert report["trace"] == {"id": TRACE_ID, "url": TRACE_URL}
    assert pipeline.load_json(cfg.path("report.json"))["trace"] == {"id": TRACE_ID, "url": TRACE_URL}


def test_tags_name_the_runtime_and_a_test_run(tmp_path, now):
    cfg, client = traced_cfg(tmp_path, now, dry_run=True)
    cfg.store, cfg.subject_prefix = object(), "[AWS TEST] "
    pipeline.run(cfg)
    assert client.propagated[0]["tags"] == ["ai-brief", "aws", "test"]
    assert client.propagated[0]["metadata"]["dry_run"] == "True"
    assert [c.kwargs["name"] for c in client.roots[0].children][-1] == "render-validate"   # dry run: no deliver span
    assert client.roots[0].state["output"]["status"] == "dry-run"


def test_cached_stages_make_no_generation_on_the_next_run(tmp_path, now):
    cfg, client = traced_cfg(tmp_path, now)
    pipeline.run(cfg)
    pipeline.run(cfg)
    second = client.roots[1]
    assert [c.kwargs["name"] for c in second.children] == ["collect", "deep-read", "assemble", "render-validate", "deliver"]
    assert second.child("collect").state["metadata"] == {"cached": True}
    assert second.child("assemble").state["metadata"] == {"cached": True}


# ---------------- what content is sent ----------------

def test_content_capture_sends_model_input_and_output(tmp_path, now):
    cfg, client = traced_cfg(tmp_path, now)
    pipeline.run(cfg)
    triage = client.roots[0].child("triage").state
    system, user = triage["input"]
    assert system["role"] == "system" and system["content"] == pipeline.prompts.load("triage")[0]
    assert user["role"] == "user" and "story_candidates" in user["content"]
    assert len(triage["output"]["selected"]) == N
    assert client.roots[0].child("compose").state["output"]["headline"] == "H"


def test_content_capture_off_sends_usage_and_metadata_only(tmp_path, now):
    cfg, client = traced_cfg(tmp_path, now, capture_content=False)
    pipeline.run(cfg)
    for name in ("triage", "compose"):
        state = client.roots[0].child(name).state
        assert "input" not in state and "output" not in state
        assert state["usage_details"]["input"] == 800 and state["model"] == "gemini-test"
    assert client.roots[0].child("collect").state["output"]["collected"] == N   # counts are still sent


def test_recipient_and_environment_never_reach_the_trace(tmp_path, now, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "secret-gemini-key")
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-secret")

    class Refuses:
        def deliver(self, email):
            raise OSError(f"550 mailbox {email.to} unavailable")

    cfg, client = traced_cfg(tmp_path, now, mailer=Refuses())
    with pytest.raises(OSError):
        pipeline.run(cfg)
    root = client.roots[0]
    sent = json.dumps([client.propagated, root.kwargs, root.updates, root.scores,
                       [(c.kwargs, c.updates) for c in root.children]], default=str)
    assert "me@example.com" not in sent and "secret-gemini-key" not in sent and "xoxb-secret" not in sent
    assert root.child("deliver").state["status_message"] == "OSError: 550 mailbox [redacted] unavailable"
    assert root.state["level"] == "ERROR" and root.state["metadata"] == {"failed_stage": "deliver"}
    assert root.state["output"]["status"] == "failed" and root.ended == 1


def test_large_input_is_cut_not_refused(monkeypatch):
    monkeypatch.setattr(observe, "CONTENT_CAP", 50)
    assert observe.clip("x" * 50) == "x" * 50
    cut = observe.clip("x" * 80, 50)
    assert cut.startswith("x" * 50 + "\n[cut by brief.observe: 80 characters")
    assert observe.clip_json({"a": 1}, 50) == {"a": 1}
    assert observe.clip_json({"a": "y" * 80}, 50).startswith('{"a": "yyy') and "cut by brief.observe" in observe.clip_json({"a": "y" * 80}, 50)
    assert observe.clip_json({"a": object()}, 5).startswith("{'a':")
    client = FakeLangfuse()
    trace = observer(client).start_run(run_date=DAY, tags=[])
    with trace.model_call(LLMRequest("compose", "s" * 300_000, "u" * 10, {}, "compose@1")) as call:
        call.record(LLMResult({"k": "v" * 300_000}, {"model": "m"}))
    state = client.roots[0].child("compose").state
    assert len(state["input"][0]["content"]) < 200_200 and "300000 characters in total" in state["input"][0]["content"]
    assert state["input"][1]["content"] == "u" * 10
    assert isinstance(state["output"], str) and len(state["output"]) < 200_200
    assert "usage_details" not in state     # the adapter reported no token counts


# ---------------- usage mapping ----------------

def test_usage_details_buckets():
    assert observe.usage_details({}) == {}
    assert observe.usage_details({"input_tokens": 10}) == {"input": 10, "output": 0}
    assert observe.usage_details({"input_tokens": 900, "output_tokens": 250, "thinking_tokens": 50,
                                  "cached_input_tokens": 0}) == {
        "input": 900, "input_cached_tokens": 0, "output": 200, "output_reasoning_tokens": 50}
    assert observe.usage_details({"input_tokens": 5, "output_tokens": 3, "thinking_tokens": 9,
                                  "cached_input_tokens": 9}) == {
        "input": 0, "input_cached_tokens": 5, "output": 0, "output_reasoning_tokens": 3}
    assert observe.usage_details({"input_tokens": 1200, "output_tokens": 300, "cache_read_input_tokens": 40,
                                  "cache_creation_input_tokens": 0}) == {
        "input": 1200, "output": 300, "cache_read_input_tokens": 40}


def test_adapters_report_what_the_mapping_needs():
    req = LLMRequest("triage", "system text", '{"x": 1}', schemas.TRIAGE)
    client = FakeGemini([GeminiError(429), GeminiError(503), (json.dumps(GOOD), "STOP")])
    usage = GeminiLLM(client=client, models=["a", "b", "c"]).complete_json(req).usage
    assert usage["failed_models"] == [{"model": "a", "code": 429}, {"model": "b", "code": 503}]
    assert observe.usage_details(usage) == {"input": 900, "input_cached_tokens": 0, "output": 200,
                                            "output_reasoning_tokens": 50}
    claude = FakeClient(json.dumps(GOOD))
    claude.response.usage = SimpleNamespace(input_tokens=1200, output_tokens=300, cache_read_input_tokens=40,
                                            cache_creation_input_tokens=0)
    usage = AnthropicLLM(client=claude, model="m").complete_json(req).usage
    assert usage["cache_read_input_tokens"] == 40 and "cache_creation_input_tokens" not in usage
    assert observe.usage_details(usage) == {"input": 1200, "output": 300, "cache_read_input_tokens": 40}


# ---------------- hand-off adapter ----------------

def test_handoff_is_a_marked_span_not_a_generation(tmp_path, now):
    cfg, client = traced_cfg(tmp_path, now, llm=HandoffLLM(str(tmp_path / "runs" / now.date().isoformat() / "llm")))
    scripted = ScriptedLLM()
    for task in ("triage", "compose"):
        with pytest.raises(pipeline.LLMHandoffRequired) as e:
            pipeline.run(cfg)
        root = client.roots[-1]
        stop = root.child(task)
        assert stop.kwargs["as_type"] == "span" and stop.kwargs["metadata"]["adapter"] == "handoff"
        assert "hand-off" in stop.state["status_message"] and "level" not in stop.state and stop.ended == 1
        assert root.state["output"]["status"] == "handoff" and "level" not in root.state and root.ended == 1
        assert pipeline.load_json(cfg.path("report.json"))["trace"]["id"] == TRACE_ID
        req = json.load(open(e.value.request_path.replace(".md", ".json")))
        answer = scripted.complete_json(type("R", (), {"task": task, "user": req["user"]})).data
        with open(e.value.response_path, "w") as f:
            json.dump(answer, f)
    assert pipeline.run(cfg)["validation"]["ok"]
    final = client.roots[-1]
    assert not [c for c in final.children if c.kwargs["as_type"] == "generation"]
    answered = final.child("compose").state
    assert answered["metadata"] == {"adapter": "handoff", "prompt_version": pipeline.prompts.load("compose")[2]}
    assert "model" not in answered and "usage_details" not in answered and answered["output"]["headline"] == "H"


# ---------------- SDK failures never fail a run ----------------

class Exploding:
    """A Langfuse client (and observation) whose every call raises."""
    shutdowns = 0

    def __getattr__(self, name):
        def boom(*a, **kw):
            raise RuntimeError(f"langfuse down ({name})")
        return boom

    def shutdown(self):
        Exploding.shutdowns += 1
        raise RuntimeError("langfuse down (shutdown)")


def test_sdk_exceptions_are_swallowed_and_the_run_succeeds(tmp_path, now):
    def bad_propagate(**kw):
        raise RuntimeError("no otel")

    cfg = make_cfg(tmp_path, now, ScriptedLLM())
    cfg.observer = observe.Observer(Exploding(), propagate=bad_propagate)
    report = pipeline.run(cfg)
    assert report["validation"]["ok"] and report["delivery"]["status"] == "ready" and "trace" not in report
    cfg.observer.shutdown()
    assert Exploding.shutdowns == 1


def test_observation_that_breaks_after_it_was_created(tmp_path, now):
    class Flaky(FakeObservation):
        def start_observation(self, **kwargs):
            child = Flaky(**kwargs)
            self.children.append(child)
            return child

        def update(self, **kwargs):
            raise RuntimeError("update failed")

        def score_trace(self, **kwargs):
            raise RuntimeError("score failed")

        def end(self):
            raise RuntimeError("end failed")

    class FlakyClient(FakeLangfuse):
        def start_observation(self, **kwargs):
            self.roots.append(Flaky(**kwargs))
            return self.roots[-1]

        def get_trace_url(self, *, trace_id=None):
            raise RuntimeError("project lookup failed")

        def propagate(self, **kwargs):
            class Scope:
                def __enter__(self):
                    pass

                def __exit__(self, *exc):
                    raise RuntimeError("detach failed")
            return Scope()

    cfg, client = traced_cfg(tmp_path, now, client=FlakyClient())
    report = pipeline.run(cfg)
    assert report["validation"]["ok"] and report["trace"] == {"id": TRACE_ID}     # the id, without a link
    assert len(client.roots[0].children) == 7


def test_trace_or_stage_that_cannot_be_opened(tmp_path, now):
    class NoRoot(FakeLangfuse):
        def start_observation(self, **kwargs):
            raise RuntimeError("no tracer")

        def propagate(self, **kwargs):
            class Scope:
                def __enter__(self):
                    pass

                def __exit__(self, *exc):
                    raise RuntimeError("detach failed")
            return Scope()

    cfg, _ = traced_cfg(tmp_path, now, client=NoRoot())
    assert "trace" not in pipeline.run(cfg)

    class NoChildren(FakeObservation):
        def start_observation(self, **kwargs):
            raise RuntimeError("no child")

        @property
        def trace_id(self):
            raise RuntimeError("no id")

    class Client(FakeLangfuse):
        def start_observation(self, **kwargs):
            self.roots.append(NoChildren(**kwargs))
            return self.roots[-1]

    cfg, client = traced_cfg(tmp_path / "b", now, client=Client())
    report = pipeline.run(cfg)
    assert report["validation"]["ok"] and "trace" not in report and client.roots[0].ended == 1


def test_real_client_is_built_on_its_own_tracer_provider():
    pytest.importorskip("langfuse")
    from opentelemetry import trace as otel
    obs = observe.from_env({"LANGFUSE_PUBLIC_KEY": "pk-lf-own-provider", "LANGFUSE_SECRET_KEY": "sk-lf-test"})
    assert obs.enabled and type(obs.client).__name__ == "Langfuse"
    assert type(otel.get_tracer_provider()).__name__ == "ProxyTracerProvider"    # the global one is untouched
    obs.shutdown()                                                               # nothing buffered: no request


def test_trace_without_an_id_or_a_url(tmp_path, now):
    class NoId(FakeObservation):
        trace_id = None

    class Client(FakeLangfuse):
        def start_observation(self, **kwargs):
            self.roots.append(NoId(**kwargs))
            return self.roots[-1]

    cfg, _ = traced_cfg(tmp_path, now, client=Client())
    assert "trace" not in pipeline.run(cfg)
    cfg, client = traced_cfg(tmp_path / "b", now, client=FakeLangfuse(url=None))
    assert pipeline.run(cfg)["trace"] == {"id": TRACE_ID}
    assert client.roots[0].ended == 1
    trace = cfg.observer.start_run(run_date=DAY, tags=[])
    assert trace.finish({}) == {"id": TRACE_ID} and trace.finish({}) is None      # closed once


def test_validation_failure_is_a_warning_with_a_zero_score(tmp_path, now):
    class TooFew(GeminiLikeLLM):
        def complete_json(self, req):
            res = super().complete_json(req)
            if req.task == "compose":
                res.data["stories"] = res.data["stories"][:3]
            return res

    cfg, client = traced_cfg(tmp_path, now, llm=TooFew())
    assert pipeline.run(cfg)["delivery"]["status"] == "blocked"
    root = client.roots[0]
    assert {s["name"]: s["value"] for s in root.scores}["validation_ok"] == 0.0
    assert root.state["level"] == "WARNING" and root.state["output"]["status"] == "blocked"
    check = root.child("render-validate").state
    assert check["level"] == "WARNING" and check["output"]["validation_ok"] is False and check["output"]["errors"]


# ---------------- CLI: flush on every exit path, link in report and Slack ----------------

@pytest.fixture
def traced(wired, monkeypatch):  # noqa: F811
    client = FakeLangfuse()
    monkeypatch.setattr(cli, "make_observer", lambda: observer(client))
    return (*wired, client)


def test_cli_success_flushes_and_links_the_trace(traced, tmp_path):
    run, s3, notifier, state, client = traced
    state["llm"] = GeminiLikeLLM()
    assert run() == cli.EXIT_OK
    assert client.shutdowns == 1 and client.roots[0].ended == 1
    assert client.propagated[0]["tags"] == ["ai-brief", "aws"]
    assert f"*Trace*  <{TRACE_URL}|Langfuse trace>" in body(notifier.sent[0])
    uploaded = next(json.loads(v) for (_, k), v in s3.objects.items() if k.endswith("/report.json"))
    assert uploaded["trace"] == {"id": TRACE_ID, "url": TRACE_URL}


def test_cli_flushes_on_api_failure_exit_11(traced):
    run, _, notifier, state, client = traced

    class ApiDown(ScriptedLLM):
        def complete_json(self, req):
            raise LLMOutputInvalid("triage: every Gemini model failed")

    state["llm"] = ApiDown()
    assert run() == cli.EXIT_API_FAILED
    assert client.shutdowns == 1
    root = client.roots[0]
    assert root.ended == 1 and root.state["level"] == "ERROR" and root.state["metadata"] == {"failed_stage": "triage"}
    failed = root.child("triage")
    assert failed.kwargs["as_type"] == "generation" and failed.state["level"] == "ERROR" and failed.ended == 1
    assert "every Gemini model failed" in failed.state["status_message"]
    assert f"<{TRACE_URL}|Langfuse trace>" in body(notifier.sent[0])


def test_cli_flushes_on_the_time_limit(traced, monkeypatch):
    run, _, notifier, state, client = traced

    class Slow(ScriptedLLM):
        def complete_json(self, req):
            time.sleep(30)

    state["llm"] = Slow()
    monkeypatch.setenv("BRIEF_MAX_SECONDS", "1")
    assert run() == cli.EXIT_FAILED
    assert client.shutdowns == 1 and client.roots[0].ended == 1
    assert "RunTimeout" in client.roots[0].state["status_message"]
    assert "Langfuse trace" in body(notifier.sent[0])


def test_cli_flushes_on_a_code_bug_a_handoff_and_a_setup_failure(traced, monkeypatch):
    run, _, _, state, client = traced

    class Bug(ScriptedLLM):
        def complete_json(self, req):
            raise KeyError("a real bug")

    state["llm"] = Bug()
    with pytest.raises(KeyError):
        run()
    assert client.shutdowns == 1

    def handoff(cfg):
        raise pipeline.LLMHandoffRequired("req.md", "resp.json")
    monkeypatch.setattr(pipeline, "run", handoff)
    assert run() == cli.EXIT_LLM
    assert client.shutdowns == 2

    def no_key(args):
        raise SystemExit("error: --llm api needs a key")
    monkeypatch.setattr(cli, "build_config", no_key)
    with pytest.raises(SystemExit):
        run()
    assert client.shutdowns == 3


def test_cli_run_survives_a_client_that_only_raises(wired, monkeypatch):  # noqa: F811
    run, _, notifier, _ = wired
    monkeypatch.setattr(cli, "make_observer", lambda: observe.Observer(Exploding(), propagate=lambda **kw: 1 / 0))
    assert run() == cli.EXIT_OK
    assert "Trace" not in body(notifier.sent[0])


def test_cli_wires_the_observer_from_the_environment(tmp_path, monkeypatch):
    client = FakeLangfuse()
    monkeypatch.setattr(observe, "_langfuse_client", lambda **kw: client)
    monkeypatch.setattr(observe.from_env, "__kwdefaults__", {**observe.from_env.__kwdefaults__,
                                                             "client_factory": lambda **kw: client})
    captured = {}
    monkeypatch.setattr(pipeline, "run", lambda cfg: captured.update(cfg=cfg) or {"delivery": {"status": "dry-run"}})
    for name in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_CAPTURE_CONTENT", "SLACK_BOT_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    assert cli.main(["--home", str(tmp_path / "runs"), "run", "--dry-run"]) == cli.EXIT_OK
    assert not captured["cfg"].observer.enabled and client.shutdowns == 0
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-test")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "UNSET")                     # a placeholder is not a key
    assert not cli.make_observer().enabled
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-test")
    monkeypatch.setenv("LANGFUSE_CAPTURE_CONTENT", "false")
    assert cli.main(["--home", str(tmp_path / "runs"), "run", "--dry-run"]) == cli.EXIT_OK
    obs = captured["cfg"].observer
    assert obs.client is client and not obs.capture_content and client.shutdowns == 1


def test_slack_trace_line():
    assert notify.trace_line(None) == [] and notify.trace_line({}) == [] and notify.trace_line({"url": TRACE_URL}) == []
    assert notify.trace_line({"id": TRACE_ID, "url": TRACE_URL}) == [f"*Trace*  <{TRACE_URL}|Langfuse trace>"]
    assert notify.trace_line({"id": TRACE_ID}) == [f"*Trace*  `{TRACE_ID}`"]
    assert notify.trace_line({"id": "a<b", "url": "https://x/y|z"}) == ["*Trace*  `a&lt;b`"]   # not a clean link
    ok = notify.run_message("c", {"date": DAY, "trace": {"id": TRACE_ID, "url": TRACE_URL}}, duration_s=1, s3_uri=None)
    assert "Langfuse trace" in body(ok)
    assert "Trace" not in body(notify.run_message("c", {"date": DAY}, duration_s=1, s3_uri=None))
    failed = notify.failure_message("c", day=DAY, stage="triage", error="x", duration_s=1, s3_uri=None,
                                    trace={"id": TRACE_ID})
    assert f"`{TRACE_ID}`" in body(failed)
    assert cli.run_trace(None) is None


# ---------------- the real SDK, exporting to memory ----------------

def test_real_sdk_exports_the_expected_trace_without_a_network(tmp_path, now, capsys):
    """The Langfuse SDK itself with an in-memory span exporter and a mock HTTP transport: checks
    that the calls above exist in the pinned SDK and produce the attributes Langfuse reads."""
    pytest.importorskip("langfuse")
    import httpx
    from langfuse import Langfuse
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    requests = []

    def handler(request):
        requests.append((request.method, request.url.path, request.content))
        if request.url.path.endswith("/projects"):
            return httpx.Response(200, json={"data": [{"id": "p1", "name": "brief", "metadata": {},
                                                       "organization": {"id": "o1", "name": "org"}}]})
        return httpx.Response(207, json={"successes": [], "errors": []})

    exporter = InMemorySpanExporter()
    client = Langfuse(public_key="pk-lf-in-memory", secret_key="sk-lf-test", base_url="https://cloud.langfuse.com",
                      tracer_provider=TracerProvider(), span_exporter=exporter,
                      httpx_client=httpx.Client(transport=httpx.MockTransport(handler)))
    cfg = make_cfg(tmp_path, now, GeminiLikeLLM())
    cfg.observer = observe.Observer(client)
    report = pipeline.run(cfg)
    cfg.observer.shutdown()

    spans = {s.name: s for s in exporter.get_finished_spans()}
    assert set(spans) == {"ai-brief-run", "collect", "triage", "deep-read", "compose", "assemble",
                          "render-validate", "deliver"}
    root = spans["ai-brief-run"]
    trace_id = format(root.context.trace_id, "032x")
    assert all(s.context.trace_id == root.context.trace_id for s in spans.values())
    assert all(s.parent.span_id == root.context.span_id for n, s in spans.items() if n != "ai-brief-run")
    assert root.attributes["langfuse.trace.name"] == "ai-brief-run"
    assert list(root.attributes["langfuse.trace.tags"]) == ["ai-brief", "local"]
    assert root.attributes["session.id"] == f"ai-brief-{DAY}"
    triage = spans["triage"].attributes
    assert triage["langfuse.observation.type"] == "generation"
    assert triage["langfuse.observation.model.name"] == "gemini-test"
    assert json.loads(triage["langfuse.observation.usage_details"]) == {
        "input": 800, "input_cached_tokens": 100, "output": 200, "output_reasoning_tokens": 50}
    assert "story_candidates" in triage["langfuse.observation.input"]
    assert report["trace"]["id"] == trace_id
    assert report["trace"].get("url", "").endswith(f"/project/p1/traces/{trace_id}")
    scores = [json.loads(body_) for method, path, body_ in requests if path.endswith("/scores")]
    names = {s["name"] for batch in scores for s in (batch if isinstance(batch, list) else [batch])}
    assert {"stories_accepted", "dropped_by_code", "validation_ok"} <= names
    assert capsys.readouterr().out == ""      # the SDK prints nothing on stdout (the CLI's JSON channel)
