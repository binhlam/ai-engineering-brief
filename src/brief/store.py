"""The run store on S3, used when BRIEF_S3_BUCKET is set (an ECS Fargate task starts with an
empty disk every day, so nothing local survives a run).

  s3://<bucket>/sent/<YYYY-MM-DD>                 JSON marker: the brief of that day was sent
  s3://<bucket>/runs/<YYYY-MM-DD>/<UTC stamp>/    a copy of the run folder, one per run
  s3://<bucket>/history/<YYYY-MM-DD>.json         the stories that brief sent (history.py)

The client is injectable; tests use a fake and never touch the network.
"""
from __future__ import annotations

import json
import mimetypes
import os
from datetime import datetime, timezone


def utc_stamp(now: datetime | None = None) -> str:
    return (now or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _is_missing(error: Exception) -> bool:
    """True for the 'no such object' answer of S3. The role needs s3:ListBucket for this: without
    it S3 answers 403 for a missing key and the run fails instead of guessing."""
    response = getattr(error, "response", None) or {}
    code = str(response.get("Error", {}).get("Code", ""))
    return code in ("NoSuchKey", "404", "NotFound")


class S3RunStore:
    def __init__(self, bucket: str, client=None, region: str | None = None):
        self.bucket = bucket
        if client is None:
            import boto3  # imported here so local runs do not need the package
            from botocore.config import Config
            client = boto3.client("s3", region_name=region, config=Config(
                connect_timeout=10, read_timeout=30, retries={"max_attempts": 3, "mode": "standard"}))
        self.client = client

    # ---- "sent today" marker ----
    @staticmethod
    def marker_key(day: str) -> str:
        return f"sent/{day}"

    def sent(self, day: str) -> dict | None:
        """The marker of that day, or None when the brief was not sent. Any other S3 error is
        raised: without the marker the run cannot know whether it would send a duplicate."""
        try:
            obj = self.client.get_object(Bucket=self.bucket, Key=self.marker_key(day))
        except Exception as e:  # noqa: BLE001 - botocore ClientError, told apart by its code
            if _is_missing(e):
                return None
            raise
        try:
            return json.loads(obj["Body"].read())
        except ValueError:
            return {"status": "sent", "note": "marker is not JSON"}

    def mark_sent(self, day: str, info: dict) -> str:
        self.client.put_object(Bucket=self.bucket, Key=self.marker_key(day),
                               Body=json.dumps(info, ensure_ascii=False).encode("utf-8"),
                               ContentType="application/json")
        return self.uri(self.marker_key(day))

    # ---- history of sent briefs (see history.py) ----
    @staticmethod
    def history_key(day: str) -> str:
        return f"history/{day}.json"

    def _get_json(self, key: str) -> dict | None:
        try:
            obj = self.client.get_object(Bucket=self.bucket, Key=key)
        except Exception as e:  # noqa: BLE001 - botocore ClientError, told apart by its code
            if _is_missing(e):
                return None
            raise
        try:
            return json.loads(obj["Body"].read())
        except ValueError:
            return None

    def put_history(self, rec: dict) -> str:
        key = self.history_key(rec["day"])
        self.client.put_object(Bucket=self.bucket, Key=key,
                               Body=json.dumps(rec, ensure_ascii=False).encode("utf-8"),
                               ContentType="application/json")
        return self.uri(key)

    def history(self, day: str) -> dict | None:
        """The stories the brief of that day sent, or None when no brief went out. A day without a
        history file is rebuilt from the uploaded run that sent the brief the marker records: the
        run whose delivery message_id equals the marker's. A test run ([AWS TEST]) also reports
        "sent" but writes no marker, so matching the id keeps it out. A marker without an id
        (older runs) falls back to the newest sent run that is not a test run."""
        from . import history  # local import: history imports selection, which is pure

        rec = self._get_json(self.history_key(day))
        if rec is not None:
            return rec
        marker = self.sent(day)
        if marker is None:
            return None
        listing = self.client.list_objects_v2(Bucket=self.bucket, Prefix=f"runs/{day}/", Delimiter="/")
        prefixes = sorted((p["Prefix"] for p in listing.get("CommonPrefixes", [])), reverse=True)
        sent_id = marker.get("message_id")
        for prefix in prefixes:   # newest run first
            delivery = (self._get_json(prefix + "report.json") or {}).get("delivery") or {}
            if delivery.get("status") != "sent":
                continue
            if sent_id and delivery.get("message_id") != sent_id:
                continue   # another sent run of that day, e.g. a test run
            if not sent_id and str(delivery.get("marker", "")).startswith("not written"):
                continue   # a test run, when the marker cannot tell
            vlog, deep = self._get_json(prefix + "verification.json"), self._get_json(prefix + "deep.json")
            if vlog and deep:
                return history.record(day, marker.get("at"), vlog, deep.get("items", {}))
        return {"day": day, "sent_at": marker.get("at"), "stories": []}

    # ---- run folder ----
    @staticmethod
    def run_prefix(day: str, stamp: str) -> str:
        return f"runs/{day}/{stamp}/"

    def uri(self, key: str) -> str:
        return f"s3://{self.bucket}/{key}"

    def upload_run(self, run_dir: str, prefix: str) -> dict:
        """Copy every file of the run folder under the prefix. One failed file does not stop the
        others; the errors are returned, never raised."""
        uploaded, errors = 0, []
        for root, _dirs, files in os.walk(run_dir):
            for name in sorted(files):
                path = os.path.join(root, name)
                key = prefix + os.path.relpath(path, run_dir).replace(os.sep, "/")
                ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
                try:
                    with open(path, "rb") as f:
                        self.client.put_object(Bucket=self.bucket, Key=key, Body=f.read(), ContentType=ctype)
                    uploaded += 1
                except Exception as e:  # noqa: BLE001 - reported to the caller
                    errors.append({"key": key, "error": f"{type(e).__name__}: {str(e)[:200]}"})
        return {"uri": self.uri(prefix), "files": uploaded, "errors": errors}


def from_env(env=os.environ, client=None) -> S3RunStore | None:
    bucket = (env.get("BRIEF_S3_BUCKET") or "").strip()
    if not bucket:
        return None
    return S3RunStore(bucket, client=client, region=env.get("AWS_REGION") or env.get("AWS_DEFAULT_REGION") or None)
