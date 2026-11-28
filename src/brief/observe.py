"""Run observability in Langfuse: one trace per `brief run`, one span per code stage and one
generation per model call. Without keys every method is a no-op, so local runs, CI and the tests
are unchanged.

Turned on by LANGFUSE_PUBLIC_KEY + LANGFUSE_SECRET_KEY; LANGFUSE_BASE_URL selects the region
(default https://cloud.langfuse.com, the EU region).

What leaves the machine is decided here:
- trace: name `ai-brief-run`, tags (`ai-brief`, `aws` or `local`, `test`), run date, prompt
  versions, the release id (BRIEF_RELEASE / GITHUB_SHA) when the environment has one;
- code stages: counts and statuses only (items collected, pages read, stories accepted, reasons a
  story was dropped by code, validation result, delivery status and transport);
- model calls: model, adapter, prompt version, token usage, failed providers and models, and, with
  LANGFUSE_CAPTURE_CONTENT=true (the default), the model INPUT (system prompt and the JSON the
  code built from public news pages) and its OUTPUT. The brief processes public news text only,
  so this is acceptable here and it is what shows why a story was chosen. With `false`: usage and
  metadata only. Inputs over CONTENT_CAP characters are cut, never refused;
- never: API keys, tokens, environment values or the recipient address (it is removed from error
  texts before they are sent).

Observability never fails a run: every SDK error is logged on stderr and ignored. The client gets
its own tracer provider, and `Observer.shutdown()` flushes it before the process exits.
"""
from __future__ import annotations

import json
import logging
import os
from contextlib import contextmanager
from typing import Any, Callable

from .llm import LLMHandoffRequired

logger = logging.getLogger("brief.observe")

TRACE_NAME = "ai-brief-run"
DEFAULT_BASE_URL = "https://cloud.langfuse.com"
CONTENT_CAP = 200_000          # characters per captured text; larger inputs are cut
RELEASE_VARS = ("BRIEF_RELEASE", "BRIEF_IMAGE", "GITHUB_SHA")
OFF_VALUES = ("false", "0", "no", "off")


def _warn(what: str, error: BaseException) -> None:
    logger.warning("%s: %s: %s", what, type(error).__name__, str(error)[:200])


def clip(text: str, cap: int = CONTENT_CAP) -> str:
    if len(text) <= cap:
        return text
    return text[:cap] + f"\n[cut by brief.observe: {len(text)} characters in total, first {cap} sent]"


def clip_json(data: Any, cap: int = CONTENT_CAP) -> Any:
    """The object itself while it is small enough, otherwise its JSON text, cut."""
    try:
        text = json.dumps(data, ensure_ascii=False)
    except (TypeError, ValueError):
        return clip(str(data), cap)
    return data if len(text) <= cap else clip(text, cap)


def usage_details(usage: dict) -> dict[str, int]:
    """The adapters' usage record as Langfuse's non-overlapping buckets.

    Gemini: the prompt count includes cached tokens and the adapter's output count includes
    thinking tokens, so both are moved out and reported on their own (as the Portfolio backend
    does). Claude: input and output are already exclusive; cache reads and writes are added
    under Anthropic's own names when the API reported any."""
    total_in, total_out = int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0)
    if not (total_in or total_out):
        return {}
    cached = min(int(usage.get("cached_input_tokens") or 0), total_in)
    thinking = min(int(usage.get("thinking_tokens") or 0), total_out)
    details = {"input": total_in - cached, "output": total_out - thinking}
    if "cached_input_tokens" in usage:
        details["input_cached_tokens"] = cached
    if "thinking_tokens" in usage:
        details["output_reasoning_tokens"] = thinking
    for key in ("cache_read_input_tokens", "cache_creation_input_tokens"):
        if usage.get(key):
            details[key] = int(usage[key])
    return details


class _NoopObservation:
    def update(self, **kwargs: Any) -> None:
        pass

    def record(self, result: Any) -> None:
        pass


NOOP = _NoopObservation()


class _SafeObservation:
    """Forwards updates to a Langfuse observation, swallowing SDK errors."""

    def __init__(self, observation: Any, capture_content: bool = True):
        self._observation, self._capture = observation, capture_content

    def update(self, **kwargs: Any) -> None:
        try:
            self._observation.update(**kwargs)
        except Exception as e:  # noqa: BLE001 - observability must not break the run
            _warn("langfuse update failed", e)

    def record(self, result: Any) -> None:
        """The answer of a model call: model, usage and what failed before it answered."""
        usage = dict(getattr(result, "usage", None) or {})
        metadata = {k: usage[k] for k in ("adapter", "prompt_version", "failed_providers", "failed_models") if usage.get(k)}
        fields: dict[str, Any] = {"metadata": metadata}
        if usage.get("model"):
            fields["model"] = usage["model"]
        details = usage_details(usage)
        if details:
            fields["usage_details"] = details
        if self._capture:
            fields["output"] = clip_json(getattr(result, "data", None))
        self.update(**fields)


class RunTrace:
    """The trace of one run. `RunTrace()` is the disabled default: every method does nothing."""

    def __init__(self, client: Any = None, root: Any = None, *, capture_content: bool = True,
                 redact: tuple[str, ...] = (), propagation: Any = None):
        self._client, self._root, self._capture = client, root, capture_content
        self._redact = tuple(r for r in redact if r)
        self._propagation = propagation
        self._done = False

    @property
    def id(self) -> str | None:
        try:
            return getattr(self._root, "trace_id", None) or None
        except Exception:  # noqa: BLE001
            return None

    def _clean(self, error: BaseException) -> str:
        text = f"{type(error).__name__}: {str(error)[:300]}"
        for secret in self._redact:
            text = text.replace(secret, "[redacted]")
        return text

    @contextmanager
    def _observe(self, **kwargs: Any):
        if self._root is None:
            yield NOOP
            return
        try:
            observation = self._root.start_observation(**kwargs)
        except Exception as e:  # noqa: BLE001
            _warn("langfuse observation failed", e)
            yield NOOP
            return
        safe = _SafeObservation(observation, self._capture)
        try:
            yield safe
        except LLMHandoffRequired:
            safe.update(status_message="stopped: a model answer is needed (hand-off)")
            raise
        except BaseException as e:   # also the run time limit, which is a BaseException
            safe.update(level="ERROR", status_message=self._clean(e))
            raise
        finally:
            try:
                observation.end()
            except Exception as e:  # noqa: BLE001
                _warn("langfuse close failed", e)

    def span(self, name: str):
        """A code stage. Give it small numbers with `.update(output=...)`."""
        return self._observe(name=name, as_type="span")

    def model_call(self, req: Any, *, handoff: bool = False):
        """A model step. An API call is a generation; an answer read from a hand-off file is a
        plain span marked `adapter: handoff`, because no model was called by this process."""
        kwargs: dict[str, Any] = {
            "name": req.task, "as_type": "span" if handoff else "generation",
            "metadata": {"prompt_version": req.version, **({"adapter": "handoff"} if handoff else {})}}
        if self._capture:
            kwargs["input"] = [{"role": "system", "content": clip(req.system)},
                               {"role": "user", "content": clip(req.user)}]
        return self._observe(**kwargs)

    def score(self, name: str, value: float) -> None:
        if self._root is None:
            return
        try:
            self._root.score_trace(name=name, value=float(value), data_type="NUMERIC")
        except Exception as e:  # noqa: BLE001
            _warn("langfuse score failed", e)

    def finish(self, report: dict, *, error: BaseException | None = None, handoff: bool = False) -> dict | None:
        """Close the trace with the outcome of the run and its scores. Returns
        {"id": ..., "url": ...} for the report (url only when the SDK can build it)."""
        if self._root is None or self._done:
            return None
        self._done = True
        validation = report.get("validation") or {}
        output: dict[str, Any] = {"status": "handoff" if handoff else "failed" if error is not None
                                  else (report.get("delivery") or {}).get("status", "unknown")}
        for key in ("collected", "shortlisted", "read_in_full", "accepted", "rejected_by_model", "thumbnails"):
            if key in report:
                output[key] = report[key]
        if "accepted" in report:
            dropped = len(report.get("dropped_by_code") or [])
            output["dropped_by_code"] = dropped
            self.score("stories_accepted", report["accepted"])
            self.score("dropped_by_code", dropped)
            self.score("rejected_by_model", report.get("rejected_by_model") or 0)
        if "ok" in validation:
            output["validation_ok"] = bool(validation["ok"])
            self.score("validation_ok", 1 if validation["ok"] else 0)
        fields: dict[str, Any] = {"output": output}
        if error is not None:
            failed = report.get("failed") or {}
            fields.update(level="ERROR", status_message=self._clean(error),
                          metadata={"failed_stage": failed.get("stage", "unknown")})
        elif output["status"] == "blocked":
            fields.update(level="WARNING", status_message="validation failed; nothing delivered")
        _SafeObservation(self._root).update(**fields)
        for close in (getattr(self._root, "end", None), self._close_propagation):
            try:
                if close is not None:
                    close()
            except Exception as e:  # noqa: BLE001
                _warn("langfuse close failed", e)
        ref = {"id": self.id}
        if not ref["id"]:
            return None
        try:
            url = self._client.get_trace_url(trace_id=ref["id"])   # one project lookup, client timeout
            if url:
                ref["url"] = url
        except Exception as e:  # noqa: BLE001
            _warn("langfuse trace url failed", e)
        return ref

    def _close_propagation(self) -> None:
        if self._propagation is not None:
            propagation, self._propagation = self._propagation, None
            propagation.__exit__(None, None, None)


def _propagate_attributes(**kwargs: Any):
    from langfuse import propagate_attributes
    return propagate_attributes(**kwargs)


class Observer:
    """Thin facade over the Langfuse client; `Observer()` is the disabled default."""

    def __init__(self, client: Any = None, *, capture_content: bool = True, release: str = "",
                 propagate: Callable[..., Any] = _propagate_attributes):
        self.client, self.capture_content, self.release, self._propagate = client, capture_content, release, propagate

    @property
    def enabled(self) -> bool:
        return self.client is not None

    def start_run(self, *, run_date: str, tags: list[str], metadata: dict | None = None,
                  redact: tuple[str, ...] = ()) -> RunTrace:
        """Open the trace of one run. The runs of one day (a hand-off run is several processes)
        share the Langfuse session `ai-brief-<date>`."""
        if self.client is None:
            return RunTrace()
        info = {"run_date": run_date, **{k: str(v)[:200] for k, v in (metadata or {}).items() if v not in (None, "")}}
        if self.release:
            info["release"] = self.release[:200]
        propagation = None
        try:
            propagation = self._propagate(trace_name=TRACE_NAME, tags=list(tags), session_id=f"ai-brief-{run_date}",
                                          metadata=info)
            propagation.__enter__()
        except Exception as e:  # noqa: BLE001
            _warn("langfuse propagation failed", e)
            propagation = None
        try:
            root = self.client.start_observation(name=TRACE_NAME, as_type="span", metadata=info)
        except Exception as e:  # noqa: BLE001
            _warn("langfuse trace failed", e)
            try:
                if propagation is not None:
                    propagation.__exit__(None, None, None)
            except Exception as e2:  # noqa: BLE001
                _warn("langfuse close failed", e2)
            return RunTrace()
        return RunTrace(self.client, root, capture_content=self.capture_content, redact=redact, propagation=propagation)

    def shutdown(self) -> None:
        """Send what is buffered and stop the client. Called on every exit path of `brief run`."""
        if self.client is None:
            return
        try:
            self.client.shutdown()
        except Exception as e:  # noqa: BLE001
            _warn("langfuse shutdown failed", e)


def _langfuse_client(**kwargs: Any):
    """Langfuse on its own tracer provider, so no other OpenTelemetry setup is touched or exported."""
    from langfuse import Langfuse
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider

    provider = TracerProvider(resource=Resource.create({"service.name": "ai-engineering-brief"}))
    return Langfuse(tracer_provider=provider, **kwargs)


def from_env(env=os.environ, *, is_set: Callable[[str | None], bool] = lambda v: bool((v or "").strip()),
             client_factory: Callable[..., Any] = _langfuse_client) -> Observer:
    """The observer the environment asks for: disabled unless both keys hold a real value."""
    public, secret = env.get("LANGFUSE_PUBLIC_KEY"), env.get("LANGFUSE_SECRET_KEY")
    if not (is_set(public) and is_set(secret)):
        return Observer()
    release = next((env[v].strip() for v in RELEASE_VARS if (env.get(v) or "").strip()), "")
    capture = (env.get("LANGFUSE_CAPTURE_CONTENT") or "true").strip().lower() not in OFF_VALUES
    try:
        client = client_factory(public_key=public.strip(), secret_key=secret.strip(),
                                base_url=(env.get("LANGFUSE_BASE_URL") or "").strip() or DEFAULT_BASE_URL,
                                release=release or None)
    except Exception as e:  # noqa: BLE001 - a broken or missing SDK must not stop the brief
        _warn("langfuse setup failed", e)
        return Observer()
    return Observer(client, capture_content=capture, release=release)
