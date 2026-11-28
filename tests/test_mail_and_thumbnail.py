import io
import json

from PIL import Image

from brief import thumbnail
from brief.mail import Email
from brief.mail.outbox import OutboxMailer, connector_payload
from brief.mail.smtp import SmtpMailer, build_message


def jpeg(path, size=(1200, 630)):
    Image.new("RGB", size, (10, 120, 110)).save(path, "JPEG")
    return str(path)


def email_with(tmp_path):
    f = jpeg(tmp_path / "t.jpg")
    return Email(to="me@example.com", subject="S", html='<img src="cid:att0">', text="plain",
                 attachments=[{"cid": "att0", "file": f, "sha256": "abc", "filename": "thumb-00.jpg", "mimeType": "image/jpeg"}])


def test_connector_payload_shape(tmp_path):
    p = connector_payload(email_with(tmp_path))
    assert p["to"] == ["me@example.com"] and p["htmlBody"].startswith("<img") and p["body"] == "plain"
    assert p["attachments"][0]["content"].startswith("sha256:abc:") and p["attachments"][0]["inline"] is True


def test_outbox_mailer_writes_file(tmp_path):
    res = OutboxMailer(str(tmp_path / "outbox")).deliver(email_with(tmp_path))
    assert res["status"] == "ready" and json.load(open(res["path"]))["subject"] == "S"


def test_smtp_message_has_inline_cid_image(tmp_path):
    msg = build_message(email_with(tmp_path), "brief@example.com")
    assert msg.get_content_type() == "multipart/alternative"
    html_part = msg.get_payload()[1]
    assert html_part.get_content_type() == "multipart/related"
    img = html_part.get_payload()[1]
    assert img["Content-ID"] == "<att0>" and img.get_content_type() == "image/jpeg"


def test_smtp_mailer_logs_in_and_sends(tmp_path):
    sent = {}

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            sent["addr"] = (host, port)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def login(self, u, p):
            sent["login"] = (u, p)

        def send_message(self, m):
            sent["to"] = m["To"]

    env = {"BRIEF_SMTP_HOST": "smtp.test", "BRIEF_SMTP_USER": "u", "BRIEF_SMTP_PASSWORD": "p", "BRIEF_MAIL_FROM": "f@test"}
    res = SmtpMailer(smtp_factory=FakeSMTP, env=env).deliver(email_with(tmp_path))
    assert res["status"] == "sent" and sent == {"addr": ("smtp.test", 465), "login": ("u", "p"), "to": "me@example.com"}


def test_crop_to_thumb(tmp_path):
    buf = io.BytesIO()
    Image.new("RGB", (1600, 900)).save(buf, "PNG")
    dest = tmp_path / "out.jpg"
    assert thumbnail.crop_to_thumb(buf.getvalue(), str(dest)) == (1600, 900)
    assert Image.open(dest).size == (640, 336)


def test_crop_rejects_logos(tmp_path):
    buf = io.BytesIO()
    Image.new("RGB", (200, 200)).save(buf, "PNG")
    assert thumbnail.crop_to_thumb(buf.getvalue(), str(tmp_path / "x.jpg")) is None
    buf = io.BytesIO()
    Image.new("RGB", (2000, 300)).save(buf, "PNG")  # banner strip
    assert thumbnail.crop_to_thumb(buf.getvalue(), str(tmp_path / "y.jpg")) is None
