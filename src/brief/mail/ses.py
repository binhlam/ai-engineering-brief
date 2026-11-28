"""Amazon SES delivery through the SES v2 API (boto3), for hosts without SMTP credentials such
as an ECS Fargate task whose task role may send from one address.

The message is the same MIME mail SmtpMailer sends (`smtp.build_message`: multipart/related with
inline cid images), handed to `sesv2.send_email` as raw content. Settings from the environment:
  BRIEF_MAIL_FROM   verified SES sender address (required)
  AWS_REGION        SES region (boto3 itself only reads AWS_DEFAULT_REGION, so it is passed on)
Credentials come from the usual AWS chain (the task role on Fargate).
"""
from __future__ import annotations

import os

from . import Email
from .smtp import build_message


def region(env=os.environ) -> str | None:
    return env.get("AWS_REGION") or env.get("AWS_DEFAULT_REGION") or None


class SesMailer:
    def __init__(self, client=None, env=os.environ):
        self.sender = env["BRIEF_MAIL_FROM"]
        if client is None:
            import boto3  # imported here so local runs do not need the package
            client = boto3.client("sesv2", region_name=region(env))
        self.client = client

    def deliver(self, email: Email) -> dict:
        msg = build_message(email, self.sender)
        recipients = [a.strip() for a in email.to.split(",") if a.strip()]
        response = self.client.send_email(
            FromEmailAddress=self.sender,
            Destination={"ToAddresses": recipients},
            Content={"Raw": {"Data": msg.as_bytes()}},
        )
        return {"transport": "ses", "status": "sent", "message_id": response.get("MessageId")}
