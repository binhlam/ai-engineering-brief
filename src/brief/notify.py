"""Slack notice after a run, used when SLACK_BOT_TOKEN and BRIEF_SLACK_CHANNEL are set.

One `chat.postMessage` call through the Slack Web API with the standard library (no SDK). The
layout matches the CI/CD notices of this repository (.github/scripts/notify-slack.sh): a label
line, a headline with a status icon, and the details behind a colour bar. A Slack problem is
returned as a result and never raised, so it cannot fail a run.
"""
from __future__ import annotations

import json
import os
import urllib.request

API_URL = "https://slack.com/api/chat.postMessage"
GREEN, RED, GREY, YELLOW = "#1f883d", "#cf222e", "#6e7781", "#d4a72c"


def http_post(url: str, payload: dict, token: str, timeout: float = 20) -> dict:
    request = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"), method="POST",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=utf-8"})
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - fixed https URL
        return json.loads(response.read().decode("utf-8"))


def escape(text: str) -> str:
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def seconds(value: float | None) -> str:
    if value is None:
        return "unknown"
    minutes, secs = divmod(int(round(value)), 60)
    return f"{minutes} min {secs:02d} s" if minutes else f"{secs} s"


def usage_totals(report: dict) -> dict:
    """Models and token counts over every model call of the run."""
    usage = [u for u in (report.get("llm_usage") or {}).values() if isinstance(u, dict)]
    models = []
    for u in usage:
        name = u.get("model") or u.get("adapter")
        if name and name not in models:
            models.append(name)
    return {"models": models,
            "input_tokens": sum(int(u.get("input_tokens") or 0) for u in usage),
            "output_tokens": sum(int(u.get("output_tokens") or 0) for u in usage)}


def message(channel: str, kicker: str, icon: str, headline: str, color: str, lines: list[str], footer: str = "") -> dict:
    blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": "\n".join(lines)[:2900]}}]
    if footer:
        blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": footer[:1900]}]})
    return {
        "channel": channel, "text": headline, "unfurl_links": False, "unfurl_media": False,
        "blocks": [
            {"type": "context", "elements": [{"type": "mrkdwn", "text": kicker}]},
            {"type": "header", "text": {"type": "plain_text", "text": f"{icon}  {headline}"[:150], "emoji": True}},
        ],
        "attachments": [{"color": color, "fallback": headline, "blocks": blocks}],
    }


def run_message(channel: str, report: dict, *, duration_s: float | None, s3_uri: str | None,
                subject_prefix: str = "") -> dict:
    """The notice of a run that ended without an error (sent, ready, dry-run, skipped or no-stories)."""
    day = report.get("date", "?")
    delivery = report.get("delivery") or {}
    status = delivery.get("status", "unknown")
    totals = usage_totals(report)
    tiers = ((report.get("validation") or {}).get("stats") or {}).get("tiers") or {}
    tier_text = ", ".join(f"{k} {v}" for k, v in sorted(tiers.items()) if v) or "no tier data"
    if status == "skipped":
        icon, color, headline = ":ci-skipped:", GREY, f"AI brief {day}: already sent, nothing delivered"
    elif status == "no-stories":
        icon, color, headline = ":ci-skipped:", GREY, f"AI brief {day}: no stories today, no email sent"
    elif status == "sent":
        icon, color, headline = ":deploy-live:", GREEN, f"AI brief {day} sent"
    else:
        icon, color, headline = ":ci-passed:", GREEN, f"AI brief {day} finished ({status})"
    lines = [
        f"*Delivery*  {escape(status)}" + (f" via {escape(delivery['transport'])}" if delivery.get("transport") else "")
        + (f" ({escape(delivery['reason'])})" if delivery.get("reason") else ""),
        (f"*Stories*  0 accepted of {report.get('collected', '?')} collected: {report.get('read_in_full', '?')} read in full, "
         f"{report.get('rejected_by_model', '?')} rejected by the model, {len(report.get('dropped_by_code') or [])} dropped by code, "
         f"{len(report.get('sources_failed') or [])} sources failed"
         if status == "no-stories" else
         f"*Stories*  {report.get('accepted', '?')} accepted ({escape(tier_text)})"),
        f"*Model*  {escape(', '.join(totals['models']) or 'none (cached)')}",
        f"*Tokens*  {totals['input_tokens']:,} in / {totals['output_tokens']:,} out",
        f"*Duration*  {seconds(duration_s)}",
        f"*S3*  {('`' + escape(s3_uri) + '`') if s3_uri else 'not uploaded'}",
    ]
    lines += trace_line(report.get("trace"))
    if delivery.get("marker_error"):
        lines.append(f":warning: sent marker not written: {escape(delivery['marker_error'])}")
    upload_errors = (report.get("run_store") or {}).get("errors") or []
    if upload_errors:
        lines.append(f":warning: {len(upload_errors)} file(s) not uploaded to S3")
    return message(channel, _kicker(subject_prefix), icon, headline, color, lines)


def trace_line(trace: dict | None) -> list[str]:
    """A link to the Langfuse trace of the run, or its id when the link is not known."""
    if not isinstance(trace, dict) or not trace.get("id"):
        return []
    url = str(trace.get("url") or "")
    if url.startswith("https://") and not any(c in url for c in "|<> "):
        return [f"*Trace*  <{url}|Langfuse trace>"]
    return [f"*Trace*  `{escape(trace['id'])}`"]


def failure_message(channel: str, *, day: str, stage: str, error: str, duration_s: float | None,
                    s3_uri: str | None, subject_prefix: str = "", trace: dict | None = None) -> dict:
    lines = [
        f"*Stage*  {escape(stage)}",
        f"*Error*  {escape(error)[:1500]}",
        f"*Duration*  {seconds(duration_s)}",
        f"*S3*  {('`' + escape(s3_uri) + '`') if s3_uri else 'not uploaded'}",
    ] + trace_line(trace)
    return message(channel, _kicker(subject_prefix), ":deploy-failed:", f"AI brief {day} failed at {stage}", RED, lines)


def _kicker(subject_prefix: str) -> str:
    label = "AI BRIEF · DAILY RUN"
    prefix = subject_prefix.strip()
    return f"{label} · TEST RUN {escape(prefix)}" if prefix else label


class SlackNotifier:
    def __init__(self, token: str, channel: str, post=http_post):
        self.token, self.channel, self.post = token, channel, post

    def send(self, payload: dict) -> dict:
        """Post one message. Returns {"ok": bool, ...}; never raises."""
        try:
            response = self.post(API_URL, payload, self.token)
        except Exception as e:  # noqa: BLE001 - Slack must never fail the run
            return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:200]}"}
        if not isinstance(response, dict) or not response.get("ok"):
            return {"ok": False, "error": str((response or {}).get("error", "unknown") if isinstance(response, dict) else response)[:200]}
        return {"ok": True, "ts": response.get("ts"), "channel": response.get("channel")}


def from_env(env=os.environ, post=http_post) -> SlackNotifier | None:
    token, channel = (env.get("SLACK_BOT_TOKEN") or "").strip(), (env.get("BRIEF_SLACK_CHANNEL") or "").strip()
    if not token or not channel:
        return None
    return SlackNotifier(token, channel, post=post)
