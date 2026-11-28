"""SMTP delivery. Settings from the environment:
  BRIEF_SMTP_HOST (e.g. smtp.gmail.com or email-smtp.eu-central-1.amazonaws.com)
  BRIEF_SMTP_PORT (default 465, implicit TLS)
  BRIEF_SMTP_USER, BRIEF_SMTP_PASSWORD, BRIEF_MAIL_FROM
"""
from __future__ import annotations

import os
import smtplib
from email.message import EmailMessage

from . import Email


def build_message(email: Email, sender: str) -> EmailMessage:
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = sender, email.to, email.subject
    msg.set_content(email.text)
    msg.add_alternative(email.html, subtype="html")
    html_part = msg.get_payload()[1]
    for a in email.attachments:  # inline images, referenced from the HTML as cid:attN
        with open(a["file"], "rb") as f:
            html_part.add_related(f.read(), maintype="image", subtype="jpeg",
                                  cid=f'<{a["cid"]}>', filename=a["filename"], disposition="inline")
    return msg


class SmtpMailer:
    def __init__(self, smtp_factory=smtplib.SMTP_SSL, env=os.environ):
        self.factory = smtp_factory
        self.host = env["BRIEF_SMTP_HOST"]
        self.port = int(env.get("BRIEF_SMTP_PORT", "465"))
        self.user = env["BRIEF_SMTP_USER"]
        self.password = env["BRIEF_SMTP_PASSWORD"]
        self.sender = env["BRIEF_MAIL_FROM"]

    def deliver(self, email: Email) -> dict:
        msg = build_message(email, self.sender)
        with self.factory(self.host, self.port, timeout=60) as s:
            s.login(self.user, self.password)
            s.send_message(msg)
        return {"transport": "smtp", "status": "sent", "host": self.host}
