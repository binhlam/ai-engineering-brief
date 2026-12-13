"""SES mailer, S3 run store and Slack notifier against fakes: no network, no AWS account."""
import io
import json
from datetime import datetime, timezone
from email import message_from_bytes

import pytest

from brief import notify, store
from brief.mail.ses import SesMailer, region

from .test_mail_and_thumbnail import email_with


class FakeSes:
    def __init__(self):
        self.calls = []

    def send_email(self, **kw):
        self.calls.append(kw)
        return {"MessageId": "ses-123"}


class S3Error(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class FakeS3:
    """Keeps objects in a dict; `fail` maps a key substring to the error raised for it."""

    def __init__(self, fail=None):
        self.objects, self.types, self.fail = {}, {}, dict(fail or {})

    def _check(self, key):
        for part, error in self.fail.items():
            if part in key:
                raise error

    def put_object(self, Bucket, Key, Body, ContentType=None):
        self._check(Key)
        self.objects[(Bucket, Key)] = Body
        self.types[Key] = ContentType

    def get_object(self, Bucket, Key):
        self._check(Key)
        if (Bucket, Key) not in self.objects:
            raise S3Error("NoSuchKey")
        return {"Body": io.BytesIO(self.objects[(Bucket, Key)])}

    def list_objects_v2(self, Bucket, Prefix, Delimiter="/"):
        self._check(Prefix)
        subs = {Prefix + k[len(Prefix):].split(Delimiter)[0] + Delimiter
                for (b, k) in self.objects if b == Bucket and k.startswith(Prefix) and Delimiter in k[len(Prefix):]}
        return {"CommonPrefixes": [{"Prefix": p} for p in sorted(subs)]}


# ---------------- SES ----------------

def test_ses_sends_the_same_mime_message_as_smtp(tmp_path):
    client = FakeSes()
    res = SesMailer(client=client, env={"BRIEF_MAIL_FROM": "brief@example.com"}).deliver(email_with(tmp_path))
    assert res == {"transport": "ses", "status": "sent", "message_id": "ses-123"}
    call = client.calls[0]
    assert call["FromEmailAddress"] == "brief@example.com"
    assert call["Destination"] == {"ToAddresses": ["me@example.com"]}
    msg = message_from_bytes(call["Content"]["Raw"]["Data"])
    assert msg["Subject"] == "S" and msg["From"] == "brief@example.com" and msg["To"] == "me@example.com"
    assert msg.get_content_type() == "multipart/alternative"
    related = msg.get_payload()[1]
    assert related.get_content_type() == "multipart/related"
    image = related.get_payload()[1]
    assert image["Content-ID"] == "<att0>" and image.get_content_type() == "image/jpeg"


def test_ses_needs_a_sender_and_passes_the_region_on():
    with pytest.raises(KeyError):
        SesMailer(client=FakeSes(), env={})
    assert region({"AWS_REGION": "eu-central-1"}) == "eu-central-1"
    assert region({"AWS_DEFAULT_REGION": "eu-west-1"}) == "eu-west-1"
    assert region({}) is None


def test_ses_and_s3_build_boto3_clients_when_none_is_injected(monkeypatch):
    import boto3
    made = []
    monkeypatch.setattr(boto3, "client", lambda service, **kw: made.append((service, kw.get("region_name"))) or object())
    SesMailer(env={"BRIEF_MAIL_FROM": "f@example.com", "AWS_REGION": "eu-central-1"})
    assert store.from_env({"BRIEF_S3_BUCKET": "b", "AWS_REGION": "eu-central-1"}).bucket == "b"
    assert made == [("sesv2", "eu-central-1"), ("s3", "eu-central-1")]


# ---------------- S3 run store ----------------

def test_store_is_off_without_a_bucket():
    assert store.from_env({}) is None and store.from_env({"BRIEF_S3_BUCKET": "  "}) is None
    assert store.from_env({"BRIEF_S3_BUCKET": "b"}, client=FakeS3()).bucket == "b"


def test_store_marker_round_trip():
    s3 = FakeS3()
    st = store.S3RunStore("bucket", client=s3)
    assert st.sent("2026-11-27") is None
    assert st.mark_sent("2026-11-27", {"status": "sent", "message_id": "m"}) == "s3://bucket/sent/2026-11-27"
    assert st.sent("2026-11-27") == {"status": "sent", "message_id": "m"}
    assert s3.types["sent/2026-11-27"] == "application/json"
    s3.objects[("bucket", "sent/2026-11-26")] = b"not json"
    assert st.sent("2026-11-26")["status"] == "sent"   # any object at the key blocks delivery


def test_store_marker_read_error_is_raised():
    st = store.S3RunStore("bucket", client=FakeS3(fail={"sent/": S3Error("AccessDenied")}))
    with pytest.raises(S3Error):
        st.sent("2026-11-27")


def test_store_uploads_every_file_and_reports_errors(tmp_path):
    run = tmp_path / "2026-11-27"
    (run / "out").mkdir(parents=True)
    (run / "report.json").write_text("{}")
    (run / "out" / "brief.html").write_text("<p>x</p>")
    (run / "out" / "thumb.jpg").write_bytes(b"\xff\xd8")
    s3 = FakeS3(fail={"thumb": OSError("broken pipe")})
    st = store.S3RunStore("bucket", client=s3)
    prefix = st.run_prefix("2026-11-27", store.utc_stamp(datetime(2026, 11, 27, 6, 5, 9, tzinfo=timezone.utc)))
    assert prefix == "runs/2026-11-27/20261127T060509Z/"
    res = st.upload_run(str(run), prefix)
    assert res["uri"] == "s3://bucket/runs/2026-11-27/20261127T060509Z/" and res["files"] == 2
    assert res["errors"] == [{"key": prefix + "out/thumb.jpg", "error": "OSError: broken pipe"}]
    assert ("bucket", prefix + "report.json") in s3.objects and s3.types[prefix + "out/brief.html"] == "text/html"


# ---------------- Slack ----------------

REPORT = {"date": "2026-11-27", "accepted": 11,
          "llm_usage": {"triage": {"model": "claude-opus-5-5", "input_tokens": 1000, "output_tokens": 200},
                        "compose": {"model": "claude-opus-5-5", "input_tokens": 30000, "output_tokens": 4000}},
          "validation": {"stats": {"tiers": {"Official": 9, "Community": 2, "Press": 0}}},
          "delivery": {"transport": "ses", "status": "sent", "message_id": "m"}}


def text_of(payload):
    return payload["attachments"][0]["blocks"][0]["text"]["text"]


def test_slack_run_message_names_what_happened():
    p = notify.run_message("agent-ai-brief-deploy", REPORT, duration_s=312.4, s3_uri="s3://b/runs/2026-11-27/x/")
    assert p["channel"] == "agent-ai-brief-deploy" and p["text"] == "AI brief 2026-11-27 sent"
    assert p["blocks"][1]["text"]["text"].startswith(":deploy-live:")
    assert p["attachments"][0]["color"] == notify.GREEN
    body = text_of(p)
    for part in ("sent via ses", "11 accepted (Community 2, Official 9)", "claude-opus-5-5",
                 "31,000 in / 4,200 out", "5 min 12 s", "`s3://b/runs/2026-11-27/x/`"):
        assert part in body, part


def test_slack_run_message_variants():
    skipped = {**REPORT, "delivery": {"status": "skipped", "reason": "already sent today (s3://b/sent/2026-11-27)"}}
    p = notify.run_message("c", skipped, duration_s=4, s3_uri=None, subject_prefix="[AWS TEST] ")
    assert "already sent" in p["text"] and p["attachments"][0]["color"] == notify.GREY
    assert "TEST RUN [AWS TEST]" in p["blocks"][0]["elements"][0]["text"]
    assert "not uploaded" in text_of(p) and "4 s" in text_of(p)
    empty = {"date": "2026-11-27", "accepted": 0, "collected": 40, "read_in_full": 7, "rejected_by_model": 6,
             "dropped_by_code": [{"id": "a"}], "sources_failed": [],
             "delivery": {"status": "no-stories", "reason": "no story passed the checks"}}
    p = notify.run_message("c", empty, duration_s=41, s3_uri=None)
    assert p["text"] == "AI brief 2026-11-27: no stories today, no email sent" and p["attachments"][0]["color"] == notify.GREY
    assert "no story passed the checks" in text_of(p)
    assert "0 accepted of 40 collected: 7 read in full, 6 rejected by the model, 1 dropped by code, 0 sources failed" in text_of(p)
    dry = {"date": "2026-11-27", "delivery": {"status": "dry-run", "marker_error": "OSError: x"},
           "llm_usage": {"triage": {"adapter": "fake"}}, "run_store": {"errors": [{"key": "k"}]}}
    body = text_of(notify.run_message("c", dry, duration_s=None, s3_uri=None))
    assert "fake" in body and "sent marker not written" in body and "1 file(s) not uploaded" in body and "unknown" in body
    assert "none (cached)" in text_of(notify.run_message("c", {"delivery": {}}, duration_s=1, s3_uri=None))


def test_slack_failure_message_has_stage_and_escaped_error():
    p = notify.failure_message("c", day="2026-11-27", stage="compose", error="APIError: <429> quota & more",
                               duration_s=61, s3_uri="s3://b/p/")
    assert p["text"] == "AI brief 2026-11-27 failed at compose" and p["attachments"][0]["color"] == notify.RED
    assert "&lt;429&gt; quota &amp; more" in text_of(p) and "*Stage*  compose" in text_of(p)


def test_slack_notifier_posts_and_never_raises():
    seen = []

    def ok(url, payload, token):
        seen.append((url, payload["channel"], token))
        return {"ok": True, "ts": "1.2", "channel": "C1"}

    n = notify.from_env({"SLACK_BOT_TOKEN": "xoxb-test", "BRIEF_SLACK_CHANNEL": "agent-ai-brief-deploy"}, post=ok)
    assert n.send({"channel": n.channel}) == {"ok": True, "ts": "1.2", "channel": "C1"}
    assert seen == [(notify.API_URL, "agent-ai-brief-deploy", "xoxb-test")]

    def refused(url, payload, token):
        return {"ok": False, "error": "not_in_channel"}

    def down(url, payload, token):
        raise OSError("no route")

    assert notify.SlackNotifier("t", "c", post=refused).send({}) == {"ok": False, "error": "not_in_channel"}
    assert notify.SlackNotifier("t", "c", post=down).send({}) == {"ok": False, "error": "OSError: no route"}
    assert notify.SlackNotifier("t", "c", post=lambda *a: "html page").send({})["ok"] is False


def test_slack_is_off_without_token_or_channel():
    assert notify.from_env({}) is None
    assert notify.from_env({"SLACK_BOT_TOKEN": "x"}) is None and notify.from_env({"BRIEF_SLACK_CHANNEL": "c"}) is None


def test_slack_http_post_sends_json_with_bearer_token(monkeypatch):
    captured = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b'{"ok": true}'

    def fake_urlopen(request, timeout):
        captured.update(url=request.full_url, auth=request.get_header("Authorization"),
                        body=json.loads(request.data), timeout=timeout, method=request.get_method())
        return Response()

    monkeypatch.setattr(notify.urllib.request, "urlopen", fake_urlopen)
    assert notify.http_post(notify.API_URL, {"channel": "c"}, "xoxb-test") == {"ok": True}
    assert captured == {"url": notify.API_URL, "auth": "Bearer xoxb-test", "body": {"channel": "c"},
                        "timeout": 20, "method": "POST"}
