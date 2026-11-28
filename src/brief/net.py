"""The only place that talks HTTP. Tests replace `fetch` with a fake."""
from __future__ import annotations

import urllib.error
import urllib.request
from dataclasses import dataclass

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/130 Safari/537.36 ai-engineering-brief/1.0")


@dataclass
class Response:
    status: int
    url: str            # final URL after redirects
    content_type: str
    body: bytes


def fetch(url: str, *, timeout: float = 20, limit: int = 3_000_000, method: str = "GET",
          accept: str = "*/*") -> Response:
    """GET (or HEAD) a URL. HTTP errors come back as a Response with their status; network
    errors raise OSError."""
    req = urllib.request.Request(url, method=method, headers={"User-Agent": UA, "Accept": accept})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read(limit) if method == "GET" else b""
            return Response(r.status, r.geturl(), r.headers.get("Content-Type", ""), body)
    except urllib.error.HTTPError as e:
        return Response(e.code, url, e.headers.get("Content-Type", "") if e.headers else "", b"")
