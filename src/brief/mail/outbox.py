from __future__ import annotations

import json
import os

from . import Email


def connector_payload(email: Email) -> dict:
    """Arguments for the Gmail connector's send_message, attachments in cid order."""
    return {
        "to": [email.to],
        "subject": email.subject,
        "body": email.text,
        "htmlBody": email.html,
        "attachments": [{"content": f'sha256:{a["sha256"]}:{a["file"]}', "filename": a["filename"],
                         "mimeType": a.get("mimeType", "image/jpeg"), "inline": True}
                        for a in email.attachments],
    }


class OutboxMailer:
    def __init__(self, directory: str):
        self.dir = directory

    def deliver(self, email: Email) -> dict:
        os.makedirs(self.dir, exist_ok=True)
        path = os.path.join(self.dir, "email.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(connector_payload(email), f, ensure_ascii=False, indent=1)
        return {"transport": "outbox", "status": "ready", "path": path}
