"""Cloud adapter: one Claude API request per task, with structured output (JSON schema).

Needs `pip install anthropic` and ANTHROPIC_API_KEY. Model and effort come from the
environment so they can be tuned without code changes:
  BRIEF_MODEL   default claude-opus-5-5 (claude-sonnet-5-5 / claude-haiku-5-5 are cheaper)
  BRIEF_EFFORT  default low  (low | medium | high)
"""
from __future__ import annotations

import json
import os

from . import LLMOutputInvalid, LLMRequest, LLMResult, validate

DEFAULT_MODEL = "claude-opus-5-5"
MAX_TOKENS = 16000
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AnthropicLLM:
    def __init__(self, client=None, model: str | None = None, effort: str | None = None):
        if client is None:
            import anthropic  # imported here so local runs do not need the package
            client = anthropic.Anthropic()
        self.client = client
        self.model = model or os.environ.get("BRIEF_MODEL", DEFAULT_MODEL)
        self.effort = effort or os.environ.get("BRIEF_EFFORT", "low")

    def complete_json(self, req: LLMRequest) -> LLMResult:
        response = self.client.beta.messages.create(
            model=self.model,
            max_tokens=MAX_TOKENS,
            system=req.system,
            messages=[{"role": "user", "content": req.user}],
            output_config={"effort": self.effort,
                           "format": {"type": "json_schema", "schema": req.schema}},
            betas=[FALLBACK_BETA],
            fallbacks="default",   # a refused request is retried on a fallback model server-side
        )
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
        usage = {"adapter": "anthropic", "prompt_version": req.version, "model": getattr(response, "model", self.model),
                 "input_tokens": u.input_tokens, "output_tokens": u.output_tokens}
        for key in ("cache_read_input_tokens", "cache_creation_input_tokens"):   # only with prompt caching
            if isinstance(getattr(u, key, None), int) and getattr(u, key):
                usage[key] = getattr(u, key)
        return LLMResult(validate(data, req.schema), usage)
