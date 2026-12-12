"""Transport layer for talking to the GitHub REST API.

Two modes, chosen per call:

1. If the ``GITHUB_TOKEN`` environment variable is set, requests go through
   :mod:`urllib` against ``https://api.github.com`` with a Bearer token.
2. Otherwise the ``gh`` CLI is used (``gh api <path>``), relying on whatever
   account ``gh`` is already authenticated as.

Only GET requests are supported; CI Healer never writes through this layer.
The token is never logged, printed, or included in error messages.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import urllib.error
import urllib.parse
import urllib.request

API_BASE = "https://api.github.com"
_TIMEOUT_SECONDS = 30


class HealerAPIError(Exception):
    """A GitHub API request failed.

    ``status`` is the HTTP status code when one is known, otherwise ``None``
    (for example a network failure or a missing ``gh`` binary).
    """

    def __init__(self, status: int | None, message: str) -> None:
        self.status = status
        self.message = message
        if status is not None:
            super().__init__(f"GitHub API error {status}: {message}")
        else:
            super().__init__(f"GitHub API error: {message}")


class _NoAuthRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Redirect handler that never leaks the Authorization header cross-host.

    The job-logs endpoint answers with a redirect to a pre-signed download
    URL on a different host. urllib's default handler copies the original
    request headers onto the redirected request, which would forward our
    Bearer token to that host; strip it whenever the host changes.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is None:
            return None
        old_host = urllib.parse.urlparse(req.full_url).hostname
        new_host = urllib.parse.urlparse(newurl).hostname
        if new_host != old_host:
            # Request stores headers capitalised (e.g. "Authorization").
            new_req.headers = {
                key: value
                for key, value in new_req.headers.items()
                if key.lower() != "authorization"
            }
            new_req.unredirected_hdrs = {
                key: value
                for key, value in new_req.unredirected_hdrs.items()
                if key.lower() != "authorization"
            }
        return new_req


def _token() -> str | None:
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    return token or None


def _request_via_token(path: str, token: str) -> bytes:
    url = f"{API_BASE}/{path.lstrip('/')}"
    request = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "ci-healer",
        },
        method="GET",
    )
    opener = urllib.request.build_opener(_NoAuthRedirectHandler())
    try:
        with opener.open(request, timeout=_TIMEOUT_SECONDS) as response:
            return response.read()
    except urllib.error.HTTPError as exc:
        raise HealerAPIError(exc.code, _error_message(exc)) from None
    except urllib.error.URLError as exc:
        raise HealerAPIError(None, f"network error: {exc.reason}") from None


def _error_message(exc: urllib.error.HTTPError) -> str:
    """Best-effort extraction of GitHub's ``message`` field from an error."""
    try:
        body = exc.read()
    except Exception:
        return exc.reason or "request failed"
    try:
        payload = json.loads(body.decode("utf-8", errors="replace"))
    except (ValueError, UnicodeDecodeError):
        payload = None
    if isinstance(payload, dict) and payload.get("message"):
        return str(payload["message"])
    text = body.decode("utf-8", errors="replace").strip()
    return text[:200] if text else (exc.reason or "request failed")


def _request_via_gh(path: str) -> bytes:
    try:
        result = subprocess.run(
            ["gh", "api", path.lstrip("/")],
            capture_output=True,
            timeout=_TIMEOUT_SECONDS,
            check=False,
        )
    except FileNotFoundError:
        raise HealerAPIError(
            None,
            "gh CLI not found and GITHUB_TOKEN is not set; "
            "install gh and run `gh auth login`, or set GITHUB_TOKEN",
        ) from None
    except subprocess.TimeoutExpired:
        raise HealerAPIError(None, f"gh api timed out after {_TIMEOUT_SECONDS}s") from None
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        # gh reports HTTP failures like: gh: Not Found (HTTP 404)
        match = re.search(r"\(HTTP (\d{3})\)", stderr)
        status = int(match.group(1)) if match else None
        raise HealerAPIError(status, stderr or "gh api failed")
    return result.stdout


def _get_bytes(path: str) -> bytes:
    token = _token()
    if token is not None:
        return _request_via_token(path, token)
    return _request_via_gh(path)


def api_get(path: str):
    """GET ``path`` (e.g. ``repos/OWNER/REPO/actions/runs``) as parsed JSON."""
    raw = _get_bytes(path)
    try:
        return json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise HealerAPIError(None, f"response for {path} was not valid JSON") from exc


def api_get_text(path: str) -> str:
    """GET ``path`` as text. Follows redirects (job logs) without leaking auth."""
    raw = _get_bytes(path)
    return raw.decode("utf-8", errors="replace")
