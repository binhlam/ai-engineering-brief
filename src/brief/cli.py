"""Command line.

  brief run       [--llm handoff|api] [--mail outbox|smtp|ses] [--dry-run] [--fresh]
  brief mark-sent [--message-id ID]      (after the Gmail connector sent outbox/email.json)
  brief status
  brief reset --from collect|triage|deep|compose|assemble   (redo a stage and everything after it)

Exit codes of `run`: 0 finished (see report), 10 a model answer is needed (hand-off),
11 the model API failed (re-run with --llm handoff to let the Claude Code session answer),
1 failed (validation, error or the run time limit BRIEF_MAX_SECONDS), 3 already sent today.

After every `run`, when the environment asks for it: the run folder is copied to S3
(BRIEF_S3_BUCKET) and one notice is posted to Slack (SLACK_BOT_TOKEN + BRIEF_SLACK_CHANNEL).
With LANGFUSE_PUBLIC_KEY + LANGFUSE_SECRET_KEY the run is traced in Langfuse (see observe.py) and
the trace is flushed on every exit path. None of these can change the exit code.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import sys
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from . import notify, observe, pipeline, store
from .llm import LLMHandoffRequired, LLMOutputInvalid

EXIT_OK, EXIT_FAILED, EXIT_SENT, EXIT_LLM, EXIT_API_FAILED = 0, 1, 3, 10, 11
DEFAULT_HOME = Path(__file__).resolve().parents[2] / "runs"
DEFAULT_MAX_SECONDS_CLOUD = 2700   # 45 minutes: --llm api with BRIEF_S3_BUCKET set (the Fargate task)


class RunTimeout(BaseException):
    """The run exceeded BRIEF_MAX_SECONDS. A BaseException so that the broad `except Exception`
    blocks around feeds, pages and thumbnails cannot swallow it."""


def max_seconds(llm: str, env=os.environ) -> int:
    """Hard limit for one run in seconds; 0 means no limit (the local default)."""
    raw = (env.get("BRIEF_MAX_SECONDS") or "").strip()
    if raw:
        try:
            return max(0, int(raw))
        except ValueError:
            raise SystemExit("error: BRIEF_MAX_SECONDS must be a whole number of seconds") from None
    if llm == "api" and (env.get("BRIEF_S3_BUCKET") or "").strip():
        return DEFAULT_MAX_SECONDS_CLOUD
    return 0


@contextmanager
def time_limit(seconds: int):
    """Raise RunTimeout in the main thread when the block runs longer than `seconds`."""
    if not seconds or not hasattr(signal, "SIGALRM"):
        yield
        return

    def on_alarm(signum, frame):
        raise RunTimeout(f"the run exceeded the limit of {seconds} s (BRIEF_MAX_SECONDS)")

    previous = signal.signal(signal.SIGALRM, on_alarm)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


PROVIDER_KEYS = {"anthropic": "ANTHROPIC_API_KEY", "gemini": "GEMINI_API_KEY"}   # in order of preference
UNSET_VALUES = ("", "unset", "none", "changeme")


def key_is_set(value: str | None) -> bool:
    """A real key, not an empty value or the placeholder a secret store was created with
    (SSM cannot hold an empty string, so unused keys carry a placeholder such as "UNSET")."""
    v = (value or "").strip().lower()
    return v not in UNSET_VALUES and not v.startswith("placeholder")


def api_providers(env=os.environ) -> list[str]:
    """Providers `--llm api` will try, in order. The rule is the key: Claude when ANTHROPIC_API_KEY
    holds a real key, then Gemini when GEMINI_API_KEY does. So moving to Claude means storing its key,
    and nothing else; the other provider, if its key is still there, becomes the reserve.
    BRIEF_LLM_PROVIDER=anthropic|gemini puts that provider first."""
    available = [name for name, var in PROVIDER_KEYS.items() if key_is_set(env.get(var))]
    forced = env.get("BRIEF_LLM_PROVIDER", "").strip().lower()
    if forced in available:
        available.remove(forced)
        available.insert(0, forced)
    if not available:
        raise SystemExit("error: --llm api needs ANTHROPIC_API_KEY or GEMINI_API_KEY (for example in .env)")
    return available


def api_provider(env=os.environ) -> str:
    return api_providers(env)[0]


def _provider(name: str):
    if name == "gemini":
        from .llm.gemini_api import GeminiLLM
        return GeminiLLM()
    from .llm.anthropic_api import AnthropicLLM
    return AnthropicLLM()


def make_llm(kind: str, run_dir: str):
    if kind == "api":
        from .llm.fallback import FallbackLLM
        return FallbackLLM([(name, _provider(name)) for name in api_providers()])
    from .llm.handoff import HandoffLLM
    return HandoffLLM(os.path.join(run_dir, "llm"))


def make_mailer(kind: str, run_dir: str):
    if kind == "smtp":
        from .mail.smtp import SmtpMailer
        return SmtpMailer()
    if kind == "ses":
        from .mail.ses import SesMailer
        return SesMailer()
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
                           dry_run=getattr(args, "dry_run", False),
                           subject_prefix=os.environ.get("BRIEF_SUBJECT_PREFIX", ""),
                           store=make_store())


def make_store():
    return store.from_env()


def make_notifier():
    return notify.from_env()


def make_observer() -> observe.Observer:
    """Langfuse when both keys hold a real value (placeholders such as UNSET count as not set)."""
    try:
        return observe.from_env(is_set=key_is_set)
    except Exception as e:  # noqa: BLE001 - observability must never stop a run
        print(json.dumps({"observer_error": f"{type(e).__name__}: {str(e)[:300]}"}), file=sys.stderr)
        return observe.Observer()


def cmd_run(args) -> int:
    if not args.to and not args.dry_run:
        print("error: --to or BRIEF_TO is required unless --dry-run", file=sys.stderr)
        return EXIT_FAILED
    started = time.monotonic()
    out = {"report": None, "failure": None, "handoff": False}
    cfg = None
    observer = make_observer()
    try:
        with time_limit(max_seconds(args.llm)):
            cfg = build_config(args)
            cfg.observer = observer
            return _run(cfg, args, out)
    except RunTimeout as e:
        out["failure"] = str(e)
        print(json.dumps({"status": "timeout", "error": str(e)}))
        return EXIT_FAILED
    except BaseException as e:  # noqa: BLE001 - recorded for the notice, then raised unchanged
        out["failure"] = out["failure"] or f"{type(e).__name__}: {str(e)[:300]}"
        raise
    finally:
        observer.shutdown()   # flush the trace first: also after a failure, exit 11 and the time limit
        finish(cfg, out, time.monotonic() - started)


def _run(cfg: pipeline.Config, args, out: dict) -> int:
    try:
        report = pipeline.run(cfg)
    except LLMHandoffRequired as e:
        out["handoff"] = True
        print(json.dumps({"status": "llm_needed", "request": e.request_path, "write_answer_to": e.response_path}))
        return EXIT_LLM
    except LLMOutputInvalid as e:
        out["failure"] = f"{type(e).__name__}: {str(e)[:300]}"
        if args.llm == "api":
            return api_failed(e)
        print(json.dumps({"status": "llm_answer_invalid", "error": str(e),
                          "hint": "fix or delete the answer file named in the error, then re-run"}))
        return EXIT_FAILED
    except Exception as e:  # noqa: BLE001 - provider SDK errors (auth, network, quota) end here
        if args.llm == "api" and _from_llm_api(e):
            out["failure"] = f"{type(e).__name__}: {str(e)[:300]}"
            return api_failed(e)
        raise
    out["report"] = report
    print(json.dumps(report, ensure_ascii=False, indent=1))
    status = report.get("delivery", {}).get("status")
    if status == "blocked":
        errors = (report.get("validation") or {}).get("errors") or []
        out["failure"] = "validation failed: " + "; ".join(str(x) for x in errors)[:300]
        return EXIT_FAILED
    if status == "skipped":
        return EXIT_SENT
    return EXIT_OK


def finish(cfg: pipeline.Config | None, out: dict, duration_s: float) -> None:
    """After every run, also a failed one: copy the run folder to S3 and post the Slack notice.
    Nothing here may raise; problems go to stderr so the exit code stays that of the run."""
    try:
        upload = upload_run(cfg) if cfg is not None and cfg.store is not None else None
        notifier = make_notifier()
        if notifier is None or out["handoff"]:
            return
        s3_uri = upload["uri"] if upload and upload["files"] else None
        prefix = cfg.subject_prefix if cfg is not None else os.environ.get("BRIEF_SUBJECT_PREFIX", "")
        if out["failure"] or out["report"] is None:
            day = cfg.run_date.isoformat() if cfg is not None else datetime.now(pipeline.BERLIN).date().isoformat()
            payload = notify.failure_message(
                notifier.channel, day=day, stage=failed_stage(cfg, out), error=out["failure"] or "unknown error",
                duration_s=duration_s, s3_uri=s3_uri, subject_prefix=prefix, trace=run_trace(cfg))
        else:
            report = {**out["report"], "run_store": upload} if upload else out["report"]
            payload = notify.run_message(notifier.channel, report, duration_s=duration_s, s3_uri=s3_uri,
                                         subject_prefix=prefix)
        result = notifier.send(payload)
        if not result["ok"]:
            print(json.dumps({"slack_notice": result}), file=sys.stderr)
    except Exception as e:  # noqa: BLE001 - reporting must never change the outcome of the run
        print(json.dumps({"finish_error": f"{type(e).__name__}: {str(e)[:300]}"}), file=sys.stderr)


def run_trace(cfg: pipeline.Config | None) -> dict | None:
    """The Langfuse trace of the run ({"id", "url"}) as the pipeline wrote it into report.json."""
    try:
        return pipeline.load_json(cfg.path("report.json")).get("trace") if cfg is not None else None
    except (OSError, ValueError, AttributeError):
        return None


def failed_stage(cfg: pipeline.Config | None, out: dict) -> str:
    """The stage the run stopped in, as recorded by the pipeline in report.json."""
    if cfg is None:
        return "setup"
    if out["report"] is not None:
        return "validate"
    try:
        return pipeline.load_json(cfg.path("report.json"))["failed"]["stage"]
    except (OSError, ValueError, KeyError):
        return "setup"


def upload_run(cfg: pipeline.Config) -> dict | None:
    """Copy the run folder to s3://<bucket>/runs/<date>/<UTC stamp>/. The target is written into
    report.json first, so the uploaded report names its own location; upload errors are added
    to the local report and printed on stderr."""
    if not os.path.isdir(cfg.run_dir):
        return None
    prefix = cfg.store.run_prefix(cfg.run_date.isoformat(), store.utc_stamp())
    report_path = cfg.path("report.json")
    has_report = os.path.exists(report_path)
    if has_report:
        report = pipeline.load_json(report_path)
        report["run_store"] = {"uri": cfg.store.uri(prefix)}
        pipeline.save_json(report_path, report)
    result = cfg.store.upload_run(cfg.run_dir, prefix)
    if result["errors"] and has_report:
        report["run_store"] = result
        pipeline.save_json(report_path, report)
    print(json.dumps({"run_store": result}), file=sys.stderr)
    return result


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
    r.add_argument("--mail", choices=["outbox", "smtp", "ses"], default=os.environ.get("BRIEF_MAIL", "outbox"))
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
