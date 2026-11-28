"""Try model providers in order: the first one that answers wins.

Used by `--llm api` when more than one provider key is configured (for example Claude first,
Gemini as the reserve). A provider that raises, for any reason, hands over to the next one; the
error of each failed provider is kept in the usage record of the answer."""
from __future__ import annotations

from . import LLM, LLMOutputInvalid, LLMRequest, LLMResult


class FallbackLLM:
    def __init__(self, providers: list[tuple[str, LLM]]):
        if not providers:
            raise ValueError("FallbackLLM needs at least one provider")
        self.providers = providers

    def complete_json(self, req: LLMRequest) -> LLMResult:
        failed = []
        for name, llm in self.providers:
            try:
                result = llm.complete_json(req)
            except Exception as e:  # noqa: BLE001 - any provider failure moves on to the next
                failed.append({"provider": name, "error": f"{type(e).__name__}: {str(e)[:200]}"})
                continue
            if failed:
                result.usage["failed_providers"] = failed
            return result
        raise LLMOutputInvalid(f"{req.task}: every model provider failed: {failed}")
