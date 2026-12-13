"""JSON schemas of the two model answers. Kept to the subset that both the API's structured
outputs and the `jsonschema` validator handle: types, required, enum,
additionalProperties=false. The upper count (12 stories, ...) is enforced in code (assemble.py); a low count never blocks a brief."""

TAGS = ["CLAUDE", "OPENAI", "GOOGLE", "META", "XAI", "AI CODING", "AI AGENTS", "DATA ENGINEERING",
        "TEXT-TO-SQL", "TIPS & BEST PRACTICES", "NEW MODEL", "BENCHMARKS", "BIG TECH AI",
        "AGENT SECURITY", "COMMUNITY DISCUSSION"]


def _obj(props: dict) -> dict:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


S = {"type": "string"}

TRIAGE = _obj({
    "selected": {"type": "array", "items": _obj({"id": S, "reason": S})},
    "hiring": {"type": "array", "items": _obj({"id": S, "reason": S})},
})

COMPOSE = _obj({
    "headline": S,
    "subtitle": S,
    "stories": {"type": "array", "items": _obj({
        "id": S, "tag": {"type": "string", "enum": TAGS}, "title": S, "summary": S, "why": S,
        "fallback_label": S, "use_official_source": {"type": "boolean"}})},
    "top_ranking": {"type": "array", "items": _obj({"id": S, "reason": S})},
    "rejected": {"type": "array", "items": _obj({"id": S, "reason": S})},
    "hiring": _obj({"items": {"type": "array", "items": _obj({"id": S, "text": S})}, "takeaway": S}),
    "charts": {"type": "array", "items": _obj({
        "title": S, "axis_max": {"type": "number"}, "source_id": S, "note": S,
        "bars": {"type": "array", "items": _obj({"label": S, "value": {"type": "number"}, "display": S})}})},
    "tip": _obj({"text": S, "id": S}),
    "rumours": S,
})
