"""The delivery port. The pipeline builds one Email and hands it to a Mailer:

- OutboxMailer (local): writes outbox/email.json in the exact shape the Gmail connector's
  send_message takes; the Claude Code session sends it and runs `brief mark-sent`.
- SmtpMailer: sends a multipart/related MIME mail with inline cid images (Gmail SMTP with an
  app password locally, or Amazon SES SMTP on AWS)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


@dataclass
class Email:
    to: str
    subject: str
    html: str
    text: str
    attachments: list[dict] = field(default_factory=list)  # render_email.py attachments.json rows


class Mailer(Protocol):
    def deliver(self, email: Email) -> dict: ...
