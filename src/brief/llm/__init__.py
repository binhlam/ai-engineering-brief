"""The model port. The pipeline only calls `LLM.complete_json`; which model runs it and how is
the adapter's business:

- GeminiLLM: calls the Gemini API (needs GEMINI_API_KEY).
- AnthropicLLM: calls the Claude API (needs ANTHROPIC_API_KEY).
- FallbackLLM: tries the configured providers in order.

All receive the same system prompt, user content and JSON schema, and all validate the
answer against the schema, so switching providers changes nothing else in the pipeline."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

import jsonschema


@dataclass
class LLMRequest:
    task: str            # "triage" | "compose"
    system: str
    user: str
    schema: dict
    version: str = ""    # prompt version, see prompts.version()


@dataclass
class LLMResult:
    data: dict
    usage: dict = field(default_factory=dict)   # input_tokens, output_tokens, model, ...


class LLM(Protocol):
    def complete_json(self, req: LLMRequest) -> LLMResult: ...


class LLMOutputInvalid(Exception):
    pass


def validate(data: dict, schema: dict) -> dict:
    try:
        jsonschema.validate(data, schema)
    except jsonschema.ValidationError as e:
        where = "/".join(str(p) for p in e.absolute_path) or "(root)"
        raise LLMOutputInvalid(f"answer does not match the schema at {where}: {e.message}") from None
    return data
