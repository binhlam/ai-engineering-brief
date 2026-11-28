"""The model port. The pipeline only calls `LLM.complete_json`; which model runs it and how is
the adapter's business:

- HandoffLLM: writes the request to a file and stops; a Claude Code session (the local
  scheduled task, on the subscription) answers it and the pipeline is re-run.
- AnthropicLLM: calls the Claude API directly (needs ANTHROPIC_API_KEY).

Both receive the same system prompt, user content and JSON schema, and both validate the
answer against the schema, so switching adapters changes nothing else in the pipeline."""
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


class LLMHandoffRequired(Exception):
    """Raised by HandoffLLM when the answer is not there yet."""

    def __init__(self, request_path: str, response_path: str):
        super().__init__(f"LLM answer needed: read {request_path}, write {response_path}")
        self.request_path = request_path
        self.response_path = response_path


class LLMOutputInvalid(Exception):
    pass


def validate(data: dict, schema: dict) -> dict:
    try:
        jsonschema.validate(data, schema)
    except jsonschema.ValidationError as e:
        where = "/".join(str(p) for p in e.absolute_path) or "(root)"
        raise LLMOutputInvalid(f"answer does not match the schema at {where}: {e.message}") from None
    return data
