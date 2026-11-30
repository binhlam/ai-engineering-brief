"""The delivery port. The pipeline builds one Email and hands it to a Mailer:

- OutboxMailer (local): writes the finished email to outbox/email.json instead of sending it.
- SmtpMailer: sends a multipart/related MIME mail with inline cid images (Gmail SMTP with an
  app password, or Amazon SES SMTP).
- SesMailer: sends the same MIME mail through the Amazon SES API with the task role."""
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
