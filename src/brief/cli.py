"""Command line.

  brief run       [--llm handoff|api] [--mail outbox|smtp] [--dry-run] [--fresh]
  brief mark-sent [--message-id ID]      (after the Gmail connector sent outbox/email.json)
  brief status
  brief reset --from collect|triage|deep|compose|assemble   (redo a stage and everything after it)

Exit codes of `run`: 0 finished (see report), 10 a model answer is needed (hand-off),
11 the model API failed (re-run with --llm handoff to let the Claude Code session answer),
1 failed (validation or error), 3 already sent today.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path

from . import pipeline
from .llm import LLMHandoffRequired, LLMOutputInvalid

EXIT_OK, EXIT_FAILED, EXIT_SENT, EXIT_LLM, EXIT_API_FAILED = 0, 1, 3, 10, 11
DEFAULT_HOME = Path(__file__).resolve().parents[2] / "runs"


def api_provider(env=os.environ) -> str:
    """`--llm api` uses Claude when ANTHROPIC_API_KEY is set, else Gemini when GEMINI_API_KEY is set,
    so switching providers means changing the key. BRIEF_LLM_PROVIDER forces one."""
    forced = env.get("BRIEF_LLM_PROVIDER", "").strip().lower()
    if forced in ("anthropic", "gemini"):
        return forced
    if env.get("ANTHROPIC_API_KEY"):
        return "anthropic"
    if env.get("GEMINI_API_KEY"):
        return "gemini"
    raise SystemExit("error: --llm api needs ANTHROPIC_API_KEY or GEMINI_API_KEY (for example in .env)")


def make_llm(kind: str, run_dir: str):
    if kind == "api":
        if api_provider() == "gemini":
            from .llm.gemini_api import GeminiLLM
            return GeminiLLM()
        from .llm.anthropic_api import AnthropicLLM
        return AnthropicLLM()
    from .llm.handoff import HandoffLLM
    return HandoffLLM(os.path.join(run_dir, "llm"))


def make_mailer(kind: str, run_dir: str):
    if kind == "smtp":
        from .mail.smtp import SmtpMailer
        return SmtpMailer()
    from .mail.outbox import OutboxMailer
    return OutboxMailer(os.path.join(run_dir, "outbox"))


def build_config(args) -> pipeline.Config:
    now = datetime.now(pipeline.BERLIN)
    run_dir = os.path.join(args.home, now.date().isoformat())
    if getattr(args, "fresh", False) and os.path.isdir(run_dir):
        shutil.rmtree(run_dir)
    return pipeline.Config(run_dir=run_dir, to=args.to or "", now=now,
                           llm=make_llm(getattr(args, "llm", "handoff"), run_dir),
                           mailer=make_mailer(getattr(args, "mail", "outbox"), run_dir),
                           dry_run=getattr(args, "dry_run", False))


def cmd_run(args) -> int:
    if not args.to and not args.dry_run:
        print("error: --to or BRIEF_TO is required unless --dry-run", file=sys.stderr)
        return EXIT_FAILED
    cfg = build_config(args)
    try:
        report = pipeline.run(cfg)
    except LLMHandoffRequired as e:
        print(json.dumps({"status": "llm_needed", "request": e.request_path, "write_answer_to": e.response_path}))
        return EXIT_LLM
    except LLMOutputInvalid as e:
        if args.llm == "api":
            return api_failed(e)
        print(json.dumps({"status": "llm_answer_invalid", "error": str(e),
                          "hint": "fix or delete the answer file named in the error, then re-run"}))
        return EXIT_FAILED
    except Exception as e:  # noqa: BLE001 - provider SDK errors (auth, network, quota) end here
        if args.llm == "api" and _from_llm_api(e):
            return api_failed(e)
        raise
    print(json.dumps(report, ensure_ascii=False, indent=1))
    status = report.get("delivery", {}).get("status")
    if status == "blocked":
        return EXIT_FAILED
    if status == "skipped":
        return EXIT_SENT
    return EXIT_OK


def _from_llm_api(e: Exception) -> bool:
    mod = type(e).__module__
    return mod.startswith(("anthropic", "google", "httpx", "httpcore")) or isinstance(e, (OSError, TimeoutError))


def api_failed(e: Exception) -> int:
    print(json.dumps({"status": "llm_api_failed", "error": f"{type(e).__name__}: {str(e)[:300]}",
                      "hint": "re-run with --llm handoff; finished stages are kept"}))
    return EXIT_API_FAILED


def cmd_mark_sent(args) -> int:
    cfg = build_config(args)
    pipeline.mark_sent(cfg, {"transport": "gmail-connector", "status": "sent", "message_id": args.message_id})
    print(json.dumps({"marked": pipeline.sent_marker(cfg)}))
    return EXIT_OK


def cmd_reset(args) -> int:
    cfg = build_config(args)
    removed = pipeline.reset(cfg, args.stage)
    print(json.dumps({"removed": removed}))
    return EXIT_OK


def cmd_status(args) -> int:
    cfg = build_config(args)
    files = sorted(os.listdir(cfg.run_dir)) if os.path.isdir(cfg.run_dir) else []
    print(json.dumps({"run_dir": cfg.run_dir, "files": files,
                      "sent": os.path.exists(pipeline.sent_marker(cfg))}, indent=1))
    return EXIT_OK


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="brief", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--home", default=os.environ.get("BRIEF_HOME", str(DEFAULT_HOME)), help="folder that holds the daily run folders")
    ap.add_argument("--to", default=os.environ.get("BRIEF_TO"), help="recipient address")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--llm", choices=["handoff", "api"], default=os.environ.get("BRIEF_LLM", "handoff"))
    r.add_argument("--mail", choices=["outbox", "smtp"], default=os.environ.get("BRIEF_MAIL", "outbox"))
    r.add_argument("--dry-run", action="store_true", help="build and validate, do not deliver")
    r.add_argument("--fresh", action="store_true", help="delete today's run folder first")
    r.set_defaults(fn=cmd_run)
    m = sub.add_parser("mark-sent")
    m.add_argument("--message-id", default=None)
    m.set_defaults(fn=cmd_mark_sent)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    z = sub.add_parser("reset")
    z.add_argument("--from", dest="stage", required=True, choices=list(pipeline.STAGES))
    z.set_defaults(fn=cmd_reset)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
