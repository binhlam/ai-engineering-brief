"""Cloud adapter: one Claude API request per task, with structured output (JSON schema).

Needs `pip install anthropic` and ANTHROPIC_API_KEY. Models and effort come from the
environment so they can be tuned without code changes:
  BRIEF_MODELS  default "claude-opus-5-5,claude-sonnet-5-5,claude-haiku-5-5": the reasoning
                model first, then cheaper fallbacks in order. The next model is used when one
                is rate-limited, overloaded, missing or unreachable. The model that answered
                is recorded in the run report.
  BRIEF_EFFORT  default low  (low | medium | high | xhigh | max)

The model list is the retry policy: the SDK's own retries are off and one request may take at
most REQUEST_TIMEOUT seconds, so three unreachable models still fit into the run's time limit.
"""
from __future__ import annotations

import json
import os

from . import LLMOutputInvalid, LLMRequest, LLMResult, validate

DEFAULT_MODELS = "claude-opus-5-5,claude-sonnet-5-5,claude-haiku-5-5"
MAX_TOKENS = 16000
FALLBACK_BETA = "server-side-fallback-2026-07-01"
RETRY_NEXT_MODEL = {404, 408, 429, 500, 502, 503, 504, 529}
REQUEST_TIMEOUT = 240.0   # seconds per request; the measured compose step takes well under two minutes


def _next_model(e: Exception) -> bool:
    """A failure of this model or of the connection, not of the request itself."""
    status = getattr(e, "status_code", None)
    if status is not None:
        return status in RETRY_NEXT_MODEL
    if isinstance(e, (OSError, TimeoutError)):
        return True
    # APITimeoutError is a subclass of APIConnectionError; checked by name so the SDK stays optional.
    return any(c.__name__ == "APIConnectionError" for c in type(e).__mro__)


def configured_models(env=None) -> list[str]:
    env = os.environ if env is None else env
    if env.get("BRIEF_MODEL") and not env.get("BRIEF_MODELS"):
        raise SystemExit("error: BRIEF_MODEL was replaced by BRIEF_MODELS (an ordered, comma-separated list)")
    models = [m.strip() for m in env.get("BRIEF_MODELS", DEFAULT_MODELS).split(",") if m.strip()]
    if not models:
        raise SystemExit("error: BRIEF_MODELS names no model")
    return models


class AnthropicLLM:
    def __init__(self, client=None, models: list[str] | None = None, effort: str | None = None):
        if client is None:
            import anthropic  # imported here so local runs do not need the package
            client = anthropic.Anthropic(timeout=REQUEST_TIMEOUT, max_retries=0)
        self.client = client
        self.models = models or configured_models()
        self.effort = effort or os.environ.get("BRIEF_EFFORT", "low")

    def complete_json(self, req: LLMRequest) -> LLMResult:
        last_error, failed = None, []
        for model in self.models:
            try:
                response = self._request(req, model)
            except Exception as e:  # noqa: BLE001 - the SDK raises APIStatusError with a status_code
                if _next_model(e):
                    last_error = e
                    failed.append({"model": model, "error": str(getattr(e, "status_code", None) or type(e).__name__)})
                    continue
                raise
            result = self._result(req, model, response)
            if failed:
                result.usage["failed_models"] = failed   # unavailable before this one answered
            return result
        raise LLMOutputInvalid(f"{req.task}: every Claude model failed ({self.models}): {last_error}")

    def _request(self, req: LLMRequest, model: str):
        params = dict(
            model=model,
            max_tokens=MAX_TOKENS,
            system=req.system,
            messages=[{"role": "user", "content": req.user}],
            output_config={"effort": self.effort,
                           "format": {"type": "json_schema", "schema": req.schema}},
        )
        if not model.startswith("claude-haiku"):   # Haiku has no server-side fallback
            # a refused request is retried on a fallback model server-side
            params.update(betas=[FALLBACK_BETA], fallbacks="default")
        return self.client.beta.messages.create(**params)

    @staticmethod
    def _result(req: LLMRequest, model: str, response) -> LLMResult:
        if response.stop_reason == "refusal":
            raise LLMOutputInvalid(f"{req.task}: the model refused ({getattr(response, 'stop_details', None)})")
        if response.stop_reason == "max_tokens":
            raise LLMOutputInvalid(f"{req.task}: answer cut off at max_tokens={MAX_TOKENS}")
        text = next((b.text for b in response.content if b.type == "text"), "")
        try:
            data = json.loads(text)
        except json.JSONDecodeError as e:
            raise LLMOutputInvalid(f"{req.task}: answer is not JSON: {e}") from None
        u = response.usage
        usage = {"adapter": "anthropic", "prompt_version": req.version, "model": getattr(response, "model", None) or model,
                 "input_tokens": u.input_tokens, "output_tokens": u.output_tokens}
        for key in ("cache_read_input_tokens", "cache_creation_input_tokens"):   # only with prompt caching
            if isinstance(getattr(u, key, None), int) and getattr(u, key):
                usage[key] = getattr(u, key)
        return LLMResult(validate(data, req.schema), usage)
