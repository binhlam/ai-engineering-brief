"""The unattended run (ECS Fargate): subject prefix, S3 sent marker and run upload, Slack notice,
run time limit. Fakes stand in for S3 and Slack; nothing leaves the test."""
import json
import os
import time

import pytest

from brief import cli, notify, pipeline, store
from brief.llm import LLMOutputInvalid

from .test_aws_adapters import FakeS3, S3Error
from .test_pipeline import Keeps, ScriptedLLM, invalid_email, make_cfg

DAY = "2026-11-27"


class SentMailer:
    def __init__(self):
        self.subjects = []

    def deliver(self, email):
        self.subjects.append(email.subject)
        return {"transport": "fake", "status": "sent", "message_id": "m1"}


class FakeNotifier:
    channel = "agent-ai-brief-deploy"

    def __init__(self, result=None):
        self.sent, self.result = [], result or {"ok": True, "ts": "1"}

    def send(self, payload):
        self.sent.append(payload)
        return self.result


def cloud_cfg(tmp_path, now, s3=None, prefix="", llm=None, mailer=None):
    cfg = make_cfg(tmp_path, now, llm or ScriptedLLM(), mailer=mailer or SentMailer())
    cfg.store = store.S3RunStore("bucket", client=s3 if s3 is not None else FakeS3())
    cfg.subject_prefix = prefix
    return cfg


def body(payload):
    return payload["attachments"][0]["blocks"][0]["text"]["text"]


# ---------------- pipeline ----------------

def test_subject_prefix_is_prepended(tmp_path, now):
    cfg = make_cfg(tmp_path, now, ScriptedLLM())
    cfg.subject_prefix = "[AWS TEST] "
    pipeline.run(cfg)
    assert cfg.mailer.emails[-1].subject == "[AWS TEST] Daily AI Engineering News Brief - 2026-11-27"


def test_sent_run_writes_local_and_s3_marker(tmp_path, now):
    s3 = FakeS3()
    cfg = cloud_cfg(tmp_path, now, s3)
    delivery = pipeline.run(cfg)["delivery"]
    assert delivery["status"] == "sent" and delivery["marker"] == f"s3://bucket/sent/{DAY}"
    assert json.loads(s3.objects[("bucket", f"sent/{DAY}")])["message_id"] == "m1"
    assert os.path.exists(pipeline.sent_marker(cfg))
    assert pipeline.load_json(cfg.path("report.json"))["delivery"]["marker"] == f"s3://bucket/sent/{DAY}"


def test_s3_marker_blocks_delivery_on_an_empty_disk(tmp_path, now):
    s3 = FakeS3()
    s3.objects[("bucket", f"sent/{DAY}")] = b'{"status": "sent"}'
    mailer = SentMailer()
    cfg = cloud_cfg(tmp_path, now, s3, mailer=mailer)
    assert not os.path.exists(pipeline.sent_marker(cfg))
    delivery = pipeline.run(cfg)["delivery"]
    assert delivery["status"] == "skipped" and f"s3://bucket/sent/{DAY}" in delivery["reason"]
    assert mailer.subjects == []


def test_test_run_neither_honours_nor_writes_a_marker(tmp_path, now):
    s3 = FakeS3()
    s3.objects[("bucket", f"sent/{DAY}")] = b'{"status": "sent", "from": "the real run"}'
    mailer = SentMailer()
    cfg = cloud_cfg(tmp_path, now, s3, prefix="[AWS TEST] ", mailer=mailer)
    os.makedirs(os.path.dirname(pipeline.sent_marker(cfg)))
    pipeline.save_json(pipeline.sent_marker(cfg), {"status": "sent", "from": "the real run"})
    delivery = pipeline.run(cfg)["delivery"]
    assert delivery["status"] == "sent" and "not written" in delivery["marker"]
    assert mailer.subjects == ["[AWS TEST] Daily AI Engineering News Brief - 2026-11-27"]
    assert json.loads(s3.objects[("bucket", f"sent/{DAY}")])["from"] == "the real run"       # untouched
    assert pipeline.load_json(pipeline.sent_marker(cfg))["from"] == "the real run"            # untouched


def test_marker_write_failure_does_not_fail_a_sent_email(tmp_path, now):
    class PutFails(FakeS3):
        def put_object(self, **kw):
            raise OSError("s3 down")

    delivery = pipeline.run(cloud_cfg(tmp_path, now, PutFails()))["delivery"]
    assert delivery["status"] == "sent" and delivery["marker_error"] == "OSError: s3 down"


def test_unreadable_marker_stops_the_run_before_sending(tmp_path, now):
    mailer = SentMailer()
    cfg = cloud_cfg(tmp_path, now, FakeS3(fail={"sent/": S3Error("AccessDenied")}), mailer=mailer)
    with pytest.raises(S3Error):
        pipeline.run(cfg)
    assert mailer.subjects == []
    assert pipeline.load_json(cfg.path("report.json"))["failed"]["stage"] == "deliver"


def test_failed_stage_is_recorded_and_cleared_on_the_next_run(tmp_path, now):
    class ComposeFails(ScriptedLLM):
        def complete_json(self, req):
            if req.task == "compose":
                raise LLMOutputInvalid("compose: answer is not JSON")
            return super().complete_json(req)

    cfg = make_cfg(tmp_path, now, ComposeFails())
    with pytest.raises(LLMOutputInvalid):
        pipeline.run(cfg)
    assert pipeline.load_json(cfg.path("report.json"))["failed"] == {
        "stage": "compose", "error": "LLMOutputInvalid: compose: answer is not JSON"}
    cfg.llm = ScriptedLLM()
    assert "failed" not in pipeline.run(cfg)


# ---------------- CLI: upload + Slack after every run ----------------

@pytest.fixture
def wired(tmp_path, now, monkeypatch):
    """cli.cmd_run with the real pipeline on fakes: returns (run, s3, notifier, state)."""
    s3, notifier, state = FakeS3(), FakeNotifier(), {"prefix": "", "llm": None, "mailer": None}
    monkeypatch.setattr(cli, "make_notifier", lambda: notifier)
    monkeypatch.setattr(cli, "build_config", lambda args: cloud_cfg(
        tmp_path, now, s3, prefix=state["prefix"], llm=state["llm"], mailer=state["mailer"]))
    for name in ("BRIEF_MAX_SECONDS", "BRIEF_S3_BUCKET", "BRIEF_SUBJECT_PREFIX"):
        monkeypatch.delenv(name, raising=False)

    def run(*extra):
        return cli.main(["--home", str(tmp_path / "runs"), "--to", "me@example.com", "run", "--llm", "api", "--mail", "ses", *extra])   # as on AWS

    return run, s3, notifier, state


def test_cli_success_uploads_the_run_and_posts_one_notice(wired, capsys):
    run, s3, notifier, _ = wired
    assert run() == cli.EXIT_OK
    keys = sorted(k for (_, k) in s3.objects)
    run_keys = [k for k in keys if k.startswith(f"runs/{DAY}/")]
    stamp = run_keys[0].split("/")[2]
    for rel in ("report.json", "brief.json", "candidates.json", "out/brief.html", "out/attachments.json", "preview/brief.html"):
        assert f"runs/{DAY}/{stamp}/{rel}" in run_keys, rel
    uploaded_report = json.loads(s3.objects[("bucket", f"runs/{DAY}/{stamp}/report.json")])
    assert uploaded_report["run_store"] == {"uri": f"s3://bucket/runs/{DAY}/{stamp}/"}
    assert uploaded_report["delivery"]["status"] == "sent"
    assert len(notifier.sent) == 1
    text = body(notifier.sent[0])
    assert notifier.sent[0]["text"] == f"AI brief {DAY} sent"
    assert f"`s3://bucket/runs/{DAY}/{stamp}/`" in text and "10 accepted (Official 10)" in text and "fake" in text
    assert json.loads(capsys.readouterr().err.strip().splitlines()[-1])["run_store"]["errors"] == []


def test_cli_second_run_is_skipped_by_the_s3_marker(wired, tmp_path):
    run, s3, notifier, _ = wired
    assert run() == cli.EXIT_OK
    os.remove(tmp_path / "runs" / "sent" / DAY)            # Fargate: the local disk is gone
    assert run() == cli.EXIT_SENT
    assert "already sent" in notifier.sent[1]["text"]


def test_cli_api_failure_still_exits_11_uploads_and_notifies(wired, capsys):
    run, s3, notifier, state = wired

    class ApiDown(ScriptedLLM):
        def complete_json(self, req):
            raise LLMOutputInvalid("triage: every Claude model failed")

    state["llm"] = ApiDown()
    assert run() == cli.EXIT_API_FAILED
    assert json.loads(capsys.readouterr().out)["status"] == "llm_api_failed"
    assert any(k.endswith("/report.json") for (_, k) in s3.objects)
    assert notifier.sent[0]["text"] == f"AI brief {DAY} failed at triage"
    assert "every Claude model failed" in body(notifier.sent[0]) and "s3://bucket/runs/" in body(notifier.sent[0])

    class NetworkDown(ScriptedLLM):
        def complete_json(self, req):
            raise TimeoutError("read timed out")

    state["llm"] = NetworkDown()
    assert run() == cli.EXIT_API_FAILED
    assert "TimeoutError: read timed out" in body(notifier.sent[1])


def test_cli_validation_failure_notifies_as_failed(wired, monkeypatch):
    run, _, notifier, _ = wired
    invalid_email(monkeypatch)
    assert run() == cli.EXIT_FAILED
    assert notifier.sent[0]["text"] == f"AI brief {DAY} failed at validate" and "validation failed" in body(notifier.sent[0])


def test_cli_quiet_day_is_sent_and_reported_as_sent(wired):
    run, _, notifier, state = wired
    state["llm"] = Keeps(3)
    assert run() == cli.EXIT_OK
    assert notifier.sent[0]["text"] == f"AI brief {DAY} sent" and "3 accepted" in body(notifier.sent[0])


def test_cli_day_without_stories_exits_0_and_says_so_on_slack(wired):
    run, s3, notifier, state = wired
    state["llm"] = Keeps(0)
    assert run() == cli.EXIT_OK
    assert len(notifier.sent) == 1
    assert notifier.sent[0]["text"] == f"AI brief {DAY}: no stories today, no email sent"
    assert notifier.sent[0]["attachments"][0]["color"] == notify.GREY
    assert "0 accepted of" in body(notifier.sent[0])
    assert any(k.endswith("/report.json") for (_, k) in s3.objects)
    assert not any(k.startswith("sent/") for (_, k) in s3.objects)      # the day is not marked as sent


def test_cli_code_bug_is_raised_after_upload_and_notice(wired):
    run, s3, notifier, state = wired

    class Bug(ScriptedLLM):
        def complete_json(self, req):
            raise KeyError("a real bug")

    state["llm"] = Bug()
    with pytest.raises(KeyError):
        run()
    assert notifier.sent[0]["text"] == f"AI brief {DAY} failed at triage" and "KeyError" in body(notifier.sent[0])
    assert any(k.endswith("/report.json") for (_, k) in s3.objects)


def test_cli_time_limit_aborts_with_exit_1_and_a_notice(wired, monkeypatch, capsys):
    run, s3, notifier, state = wired

    class Slow(ScriptedLLM):
        def complete_json(self, req):
            try:
                time.sleep(30)
            except Exception:  # noqa: BLE001 - the limit must get through a broad except
                pass
            return super().complete_json(req)

    state["llm"] = Slow()
    monkeypatch.setenv("BRIEF_MAX_SECONDS", "1")
    started = time.monotonic()
    assert run() == cli.EXIT_FAILED
    assert time.monotonic() - started < 10
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "timeout" and "BRIEF_MAX_SECONDS" in out["error"]
    assert notifier.sent[0]["text"] == f"AI brief {DAY} failed at triage" and "limit of 1 s" in body(notifier.sent[0])
    assert any(k.endswith("/report.json") for (_, k) in s3.objects)


def test_cli_upload_and_slack_problems_never_change_the_exit_code(wired, monkeypatch, capsys):
    run, s3, notifier, _ = wired
    s3.fail["runs/"] = OSError("s3 down")
    notifier.result = {"ok": False, "error": "channel_not_found"}
    assert run() == cli.EXIT_OK
    err = capsys.readouterr().err
    assert "s3 down" in err and "channel_not_found" in err
    assert "not uploaded" in body(notifier.sent[0])

    def broken():
        raise RuntimeError("notifier setup broke")
    monkeypatch.setattr(cli, "make_notifier", broken)
    assert run() == cli.EXIT_SENT                              # second run: marker from the first
    assert "notifier setup broke" in capsys.readouterr().err


def test_upload_errors_are_written_to_the_local_report(tmp_path, now):
    cfg = cloud_cfg(tmp_path, now, FakeS3(fail={"brief.json": OSError("s3 down")}))
    pipeline.run(cfg)
    result = cli.upload_run(cfg)
    assert result["errors"][0]["error"] == "OSError: s3 down"
    assert pipeline.load_json(cfg.path("report.json"))["run_store"]["errors"] == result["errors"]


def test_upload_without_a_run_folder_and_setup_failure_notice(tmp_path, now, monkeypatch):
    cfg = cloud_cfg(tmp_path, now)
    assert cli.upload_run(cfg) is None
    notifier = FakeNotifier()
    monkeypatch.setattr(cli, "make_notifier", lambda: notifier)
    monkeypatch.delenv("BRIEF_MAX_SECONDS", raising=False)

    def no_key(args):
        raise SystemExit("error: --llm api needs ANTHROPIC_API_KEY")
    monkeypatch.setattr(cli, "build_config", no_key)
    with pytest.raises(SystemExit):
        cli.main(["--home", str(tmp_path / "runs"), "--to", "a@b.c", "run", "--llm", "api", "--mail", "ses"])
    assert "failed at setup" in notifier.sent[0]["text"] and "needs ANTHROPIC_API_KEY" in body(notifier.sent[0])


# ---------------- CLI: wiring from the environment ----------------

def test_max_seconds_defaults():
    assert cli.max_seconds({}) == 0                                   # local run: no limit
    assert cli.max_seconds({"BRIEF_S3_BUCKET": "b"}) == 2700          # the Fargate task
    assert cli.max_seconds({"BRIEF_MAX_SECONDS": "90"}) == 90
    assert cli.max_seconds({"BRIEF_S3_BUCKET": "b", "BRIEF_MAX_SECONDS": "0"}) == 0
    with pytest.raises(SystemExit):
        cli.max_seconds({"BRIEF_MAX_SECONDS": "soon"})


def test_time_limit_is_cleared_when_the_block_finishes():
    import signal
    with cli.time_limit(5):
        pass
    assert signal.alarm(0) == 0
    with cli.time_limit(0):
        pass


def test_build_config_reads_prefix_store_and_ses_from_env(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "make_llm", lambda: "fake-llm")   # wiring only; `run` needs no model key here
    import boto3
    monkeypatch.setattr(boto3, "client", lambda service, **kw: (service, kw.get("region_name")))
    for k, v in {"BRIEF_SUBJECT_PREFIX": "[AWS TEST] ", "BRIEF_S3_BUCKET": "bucket", "BRIEF_MAIL_FROM": "f@example.com",
                 "AWS_REGION": "eu-central-1", "BRIEF_TO": "env@example.com"}.items():
        monkeypatch.setenv(k, v)
    captured = {}
    monkeypatch.setattr(pipeline, "run", lambda cfg: captured.update(cfg=cfg) or {"delivery": {"status": "dry-run"}})
    monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)
    assert cli.main(["--home", str(tmp_path / "runs"), "run", "--mail", "ses", "--dry-run"]) == cli.EXIT_OK
    cfg = captured["cfg"]
    assert cfg.subject_prefix == "[AWS TEST] " and cfg.test_run and cfg.to == "env@example.com"
    assert cfg.store.bucket == "bucket" and cfg.store.client == ("s3", "eu-central-1")
    assert cfg.mailer.client == ("sesv2", "eu-central-1") and cfg.mailer.sender == "f@example.com"


def test_local_defaults_have_no_store_no_prefix_no_notifier(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "make_llm", lambda: "fake-llm")   # wiring only; `run` needs no model key here
    for name in ("BRIEF_SUBJECT_PREFIX", "BRIEF_S3_BUCKET", "SLACK_BOT_TOKEN", "BRIEF_SLACK_CHANNEL", "BRIEF_MAX_SECONDS"):
        monkeypatch.delenv(name, raising=False)
    captured = {}
    monkeypatch.setattr(pipeline, "run", lambda cfg: captured.update(cfg=cfg) or {"delivery": {"status": "dry-run"}})
    assert cli.main(["--home", str(tmp_path / "runs"), "run", "--dry-run"]) == cli.EXIT_OK
    cfg = captured["cfg"]
    assert cfg.store is None and cfg.subject_prefix == "" and not cfg.test_run
    assert cli.make_notifier() is None and cli.max_seconds() == 0


def test_a_real_run_needs_a_mail_transport(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("BRIEF_MAIL", raising=False)
    assert cli.main(["--home", str(tmp_path / "runs"), "--to", "me@example.com", "run"]) == cli.EXIT_FAILED
    assert "--mail smtp|ses" in capsys.readouterr().err
