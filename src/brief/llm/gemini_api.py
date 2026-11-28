"""Gemini adapter: one generate_content call per task with a JSON schema response.

Needs `pip install google-genai` and GEMINI_API_KEY. Same prompts, schemas and validation as the
Claude adapter, so the pipeline cannot tell them apart. Models are tried in order and the next one
is used when a model is rate-limited, missing or unavailable (pattern from the Portfolio backend):
  BRIEF_GEMINI_MODELS  default "gemini-4-argon,gemini-4-neon,gemini-3.1-pro-preview,gemini-3.8-flash":
                       reasoning model first (chosen 2026-11-28 after a side-by-side run), then
                       fallbacks in order. The model that answered is recorded in the run report.
"""
from __future__ import annotations

import json
import os

from . import LLMOutputInvalid, LLMRequest, LLMResult, validate

DEFAULT_MODELS = "gemini-4-argon,gemini-4-neon,gemini-3.1-pro-preview,gemini-3.8-flash"
MAX_TOKENS = 16000
RETRY_NEXT_MODEL = {404, 429, 500, 503, 504}


class GeminiLLM:
    def __init__(self, client=None, models: list[str] | None = None, timeout_s: float = 180):
        if client is None:
            from google import genai  # imported here so other adapters do not need the package
            from google.genai import types
            client = genai.Client(api_key=os.environ["GEMINI_API_KEY"],
                                  http_options=types.HttpOptions(timeout=int(timeout_s * 1000)))
        self.client = client
        self.models = models or [m.strip() for m in os.environ.get("BRIEF_GEMINI_MODELS", DEFAULT_MODELS).split(",") if m.strip()]

    def complete_json(self, req: LLMRequest) -> LLMResult:
        config = {"system_instruction": req.system, "response_mime_type": "application/json",
                  "response_json_schema": req.schema, "max_output_tokens": MAX_TOKENS}
        last_error, failed = None, []
        for model in self.models:
            try:
                response = self.client.models.generate_content(model=model, contents=req.user, config=config)
            except Exception as e:  # noqa: BLE001 - SDK raises errors.APIError with a .code
                if getattr(e, "code", None) in RETRY_NEXT_MODEL:
                    last_error = e
                    failed.append({"model": model, "code": e.code})
                    continue
                raise
            result = self._result(req, model, response)
            if failed:
                result.usage["failed_models"] = failed   # rate-limited or unavailable before this one answered
            return result
        raise LLMOutputInvalid(f"{req.task}: every Gemini model failed ({self.models}): {last_error}")

    @staticmethod
    def _result(req: LLMRequest, model: str, response) -> LLMResult:
        candidate = (getattr(response, "candidates", None) or [None])[0]
        finish = str(getattr(candidate, "finish_reason", "") or "")
        if finish.endswith("MAX_TOKENS"):
            raise LLMOutputInvalid(f"{req.task}: answer cut off at max_output_tokens={MAX_TOKENS}")
        if finish.endswith(("SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST")):
            raise LLMOutputInvalid(f"{req.task}: Gemini blocked the answer ({finish})")
        try:
            data = json.loads(response.text or "")
        except json.JSONDecodeError as e:
            raise LLMOutputInvalid(f"{req.task}: answer is not JSON: {e}") from None
        u = getattr(response, "usage_metadata", None)
        thinking = getattr(u, "thoughts_token_count", 0) or 0
        # output_tokens is everything billed as output; thinking and cached tokens are also given on
        # their own so that observe.usage_details can report non-overlapping buckets.
        usage = {"adapter": "gemini", "prompt_version": req.version, "model": model,
                 "input_tokens": getattr(u, "prompt_token_count", 0) or 0,
                 "output_tokens": (getattr(u, "candidates_token_count", 0) or 0) + thinking,
                 "thinking_tokens": thinking,
                 "cached_input_tokens": getattr(u, "cached_content_token_count", 0) or 0}
        return LLMResult(validate(data, req.schema), usage)
