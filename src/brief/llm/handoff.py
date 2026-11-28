"""Local adapter: the Claude Code session that runs the scheduled task is the model.

First call: writes <dir>/<task>.request.json and <dir>/<task>.request.md, raises
LLMHandoffRequired. The session reads the .md, writes <dir>/<task>.response.json and re-runs
the pipeline. Second call: loads and validates the response."""
from __future__ import annotations

import json
import os

from . import LLMHandoffRequired, LLMRequest, LLMResult, validate

INSTRUCTIONS = """\
# LLM task: {task} ({version})

You are the model step of the AI Engineering Brief pipeline. Do exactly this task with the
input below. Do not search the web, do not fetch pages, do not run other tools: judge only
from the text given here.

Write your answer as one JSON object to:

    {response}

It must validate against the JSON schema at the end of this file. Write only the JSON,
UTF-8, no comments. Then re-run the pipeline command.

## System instructions

{system}

## Input

{user}

## JSON schema of the answer

```json
{schema}
```
"""


class HandoffLLM:
    adapter = "handoff"   # no model is called by this process; observe.py records a span, not a generation

    def __init__(self, directory: str):
        self.dir = directory

    def paths(self, task: str) -> tuple[str, str, str]:
        base = os.path.join(self.dir, task)
        return base + ".request.json", base + ".request.md", base + ".response.json"

    def complete_json(self, req: LLMRequest) -> LLMResult:
        req_json, req_md, resp = self.paths(req.task)
        if os.path.exists(resp):
            with open(resp, encoding="utf-8") as f:
                data = json.load(f)
            return LLMResult(validate(data, req.schema), {"adapter": "handoff", "prompt_version": req.version})
        os.makedirs(self.dir, exist_ok=True)
        with open(req_json, "w", encoding="utf-8") as f:
            json.dump({"task": req.task, "prompt_version": req.version, "system": req.system, "user": req.user,
                       "schema": req.schema, "response_path": resp}, f, ensure_ascii=False, indent=1)
        with open(req_md, "w", encoding="utf-8") as f:
            f.write(INSTRUCTIONS.format(task=req.task, version=req.version, response=resp, system=req.system, user=req.user,
                                        schema=json.dumps(req.schema, indent=1)))
        raise LLMHandoffRequired(req_md, resp)
