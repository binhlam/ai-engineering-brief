"""Prompt files and schemas, with a content-derived version.

The version is `<task>@<first 10 hex of sha256(prompt text + canonical schema JSON)>`. It changes
whenever the prompt or its schema changes, is written into every model request and into the run
report, and so ties each daily edition to the exact prompt that produced it."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from . import schemas

DIR = Path(__file__).parent
SCHEMAS = {"triage": schemas.TRIAGE, "compose": schemas.COMPOSE}


def load(task: str) -> tuple[str, dict, str]:
    system = (DIR / f"{task}.md").read_text(encoding="utf-8")
    schema = SCHEMAS[task]
    return system, schema, version(task, system, schema)


def version(task: str, system: str, schema: dict) -> str:
    digest = hashlib.sha256((system + json.dumps(schema, sort_keys=True)).encode("utf-8")).hexdigest()
    return f"{task}@{digest[:10]}"
