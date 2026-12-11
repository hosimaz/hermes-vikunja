"""A small Vikunja API v2 client (Vikunja 2.4+). Standard library only.

* Authenticates with an API token, or with a user's password: a session (a
  short-lived JWT, about 10 minutes, from ``POST /api/v2/login``) is opened on
  first use and reopened once if Vikunja answers 401. It is kept in memory and,
  when the caller gives a ``session_file`` (the profile's plugin-data folder),
  on disk (0600, keyed to server, user and password), because each
  ``hermes vikunja`` command is a new process and Vikunja allows only about ten
  sign-ins a minute from one address, shared by every agent on the machine.
  Wrong credentials are never retried; a sign-in refused by the rate limit waits
  for the time the server asks, once.
* Redirects are never followed: urllib would replay the credential header to
  wherever a redirect points, including another host.
* Reads are retried on rate limits, gateway errors and dropped connections. A
  change is retried only when the server refused it outright (429); any other
  failure without an answer is reported as "may or may not have been applied",
  never retried blindly.
* A failure is always an exception, never an empty result, and the credential
  never appears in an error message.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import random
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, Iterator, Optional, Tuple

VERSION = "1.1.0"
_MAX_RESPONSE = 32 * 1024 * 1024
_RETRY_READ = (429, 502, 503, 504)
_ATTEMPTS = 3

_SESSIONS: Dict[Tuple[str, str, str], str] = {}
_SESSIONS_LOCK = threading.Lock()


class VikunjaError(Exception):
    """An API call failed. ``status`` is the HTTP status (0 = no response)."""

    def __init__(self, message: str, status: int = 0, *, maybe_applied: bool = False, sign_in_failed: bool = False,
                 detail: str = ""):
        super().__init__(message)
        self.status = status
        self.maybe_applied = maybe_applied
        self.sign_in_failed = sign_in_failed
        self.detail = detail


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        raise urllib.error.HTTPError(
            req.full_url, code,
            f"the server redirected to {newurl}; set the URL to the final address "
            "(redirects are not followed so the credential cannot leak)",
            headers, fp,
        )


def _opener(ca_file: Optional[str]):
    context = ssl.create_default_context(cafile=ca_file) if ca_file else ssl.create_default_context()
    return urllib.request.build_opener(_NoRedirect(), urllib.request.HTTPSHandler(context=context))


def forget_sessions() -> None:
    """Drop every cached session (tests; a password change)."""
    with _SESSIONS_LOCK:
        _SESSIONS.clear()


class VikunjaClient:
    def __init__(self, url: str, credentials: Dict[str, str], *, timeout: float = 30.0,
                 ca_file: Optional[str] = None, sleep=None, session_file: Optional[Path] = None):
        self.url = url.rstrip("/")
        self._creds = dict(credentials)
        self.timeout = timeout
        self._sleep = sleep
        self._opener = _opener(ca_file)
        self._secrets = [v for k, v in self._creds.items() if k in ("api_token", "password") and len(v) >= 6]
        password = self._creds.get("password", "")
        self._session_key = (self.url, self._creds.get("username", ""),
                             hashlib.sha256(password.encode()).hexdigest()) if password else None
        self._session_file = Path(session_file) if session_file and password else None

    @property
    def uses_token(self) -> bool:
        return "api_token" in self._creds

    # ------------------------------------------------------------------ auth
    def _file_key(self) -> str:
        return hashlib.sha256("\n".join(self._session_key or ()).encode()).hexdigest()

    def _cached_session(self) -> str:
        if not self._session_key:
            return ""
        with _SESSIONS_LOCK:
            session = _SESSIONS.get(self._session_key, "")
        if session and _expires(session) > time.time() + 30:
            return session
        if self._session_file is not None:
            try:
                saved = json.loads(self._session_file.read_text(encoding="utf-8"))
                token = str(saved.get("token") or "")
                if saved.get("key") == self._file_key() and _expires(token) > time.time() + 60:
                    with _SESSIONS_LOCK:
                        _SESSIONS[self._session_key] = token
                    return token
            except (OSError, ValueError, AttributeError):
                pass
        return ""

    def _store_session(self, token: str) -> None:
        with _SESSIONS_LOCK:
            _SESSIONS[self._session_key] = token
        if self._session_file is None:
            return
        try:
            self._session_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._session_file.with_name(self._session_file.name + f".{os.getpid()}.tmp")
            fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"key": self._file_key(), "token": token}, fh)
            os.replace(tmp, self._session_file)
        except OSError:
            pass  # a cache only

    def _drop_session(self) -> None:
        with _SESSIONS_LOCK:
            _SESSIONS.pop(self._session_key, None)
        if self._session_file is not None:
            try:
                self._session_file.unlink()
            except OSError:
                pass

    def _redact(self, text: str) -> str:
        for secret in self._secrets + ([self._cached_session()] if self._session_key else []):
            if secret:
                text = text.replace(secret, "***")
        return text

    def _login(self) -> str:
        body = json.dumps({"username": self._creds["username"], "password": self._creds["password"],
                           "long_token": False}).encode()
        waited = False
        while True:
            try:
                data = self._send("POST", "/login", body, {}, "application/json")
                break
            except VikunjaError as exc:
                if exc.status == 429 and not waited:
                    waited = True  # the rate limit, not the credentials: wait as asked, once
                    (self._sleep or time.sleep)(min(60.0, getattr(exc, "retry_after", None) or 30.0))
                    continue
                if exc.status == 429:
                    raise VikunjaError("signing in to Vikunja was refused by its rate limit (about ten sign-ins a "
                                       "minute from one address, shared by every agent on this machine). Wait a "
                                       "minute, or use an API token, which needs no sign-in",
                                       429, sign_in_failed=True) from None
                if exc.status in (400, 401, 403, 404, 412):
                    why = ("this account uses two-factor sign-in, which the plugin cannot do: use an API token"
                           if "totp" in exc.detail.lower() else "wrong username or password")
                    raise VikunjaError(f"signing in to Vikunja as {self._creds['username']} failed: {why} (not "
                                       "retried: repeated failures block the account)", exc.status,
                                       sign_in_failed=True) from None
                raise
        session = str((data or {}).get("token") or "")
        if not session:
            raise VikunjaError("signing in to Vikunja returned no session")
        self._store_session(session)
        return session

    def _auth_header(self) -> Dict[str, str]:
        if self.uses_token:
            return {"Authorization": f"Bearer {self._creds['api_token']}"}
        return {"Authorization": f"Bearer {self._cached_session() or self._login()}"}

    # ------------------------------------------------------------------ calls
    def call(self, method: str, path: str, *, query: Optional[Dict[str, Any]] = None, body: Any = None,
             headers: Optional[Dict[str, str]] = None, content_type: str = "application/json") -> Any:
        read = method == "GET"
        q = {k: v for k, v in (query or {}).items() if v is not None and v != ""}
        url_path = path + (("?" + urllib.parse.urlencode(q, doseq=True)) if q else "")
        payload = None if body is None else json.dumps(body).encode("utf-8")
        relogged = False
        attempt = 0
        while True:
            try:
                return self._send(method, url_path, payload, {**self._auth_header(), **(headers or {})},
                                  content_type)
            except VikunjaError as exc:
                if exc.sign_in_failed:
                    raise
                if exc.status == 401 and not self.uses_token and not relogged:
                    relogged = True
                    self._drop_session()
                    continue
                attempt += 1
                retryable = exc.status == 429 or (read and (exc.status in _RETRY_READ or exc.status == 0))
                if not retryable or attempt >= _ATTEMPTS:
                    if not read and (exc.status == 0 or exc.status >= 500):
                        exc.maybe_applied = True
                        exc.args = (f"{exc} -- the change may or may not have been applied; check before trying "
                                    "again",)
                    raise
                delay = getattr(exc, "retry_after", None) or min(8.0, 0.5 * 2 ** attempt)
                (self._sleep or time.sleep)(delay + random.uniform(0, 0.25))

    def pages(self, path: str, query: Optional[Dict[str, Any]] = None, *, max_items: int = 5000) -> Iterator[Any]:
        """Every item of a paginated list (``items`` / ``total_pages``)."""
        page, seen = 1, 0
        while True:
            data = self.call("GET", path, query={**(query or {}), "page": page, "per_page": 50})
            items = data.get("items") if isinstance(data, dict) else data
            for item in items or []:
                yield item
                seen += 1
                if seen >= max_items:
                    return
            total = int((data or {}).get("total_pages") or 0) if isinstance(data, dict) else 0
            if not items or page >= total:
                return
            page += 1

    def _send(self, method: str, path: str, payload: Optional[bytes], headers: Dict[str, str],
              content_type: str) -> Any:
        request = urllib.request.Request(self.url + "/api/v2" + path, data=payload, method=method, headers={
            "Content-Type": content_type, "Accept": "application/json",
            "User-Agent": f"hermes-vikunja/{VERSION}", **headers})
        label = f"{method} {path.split('?')[0]}"
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                raw = response.read(_MAX_RESPONSE + 1)
        except urllib.error.HTTPError as exc:
            raise self._http_error(label, exc) from None
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise VikunjaError(self._redact(f"{label}: no answer from {self.url}: {reason}")) from None
        if len(raw) > _MAX_RESPONSE:
            raise VikunjaError(f"{label}: the response is larger than {_MAX_RESPONSE // 1024 // 1024} MB")
        if not raw.strip():
            return None
        try:
            return json.loads(raw.decode("utf-8"))
        except ValueError:
            raise VikunjaError(f"{label}: the server did not return JSON (is the url setting right? Vikunja 2.4 or "
                               "later is needed)", 200) from None

    def _http_error(self, label: str, exc: urllib.error.HTTPError) -> VikunjaError:
        text = exc.read(64 * 1024).decode("utf-8", "replace")
        detail = ""
        try:
            data = json.loads(text)
            if isinstance(data, dict):
                detail = str(data.get("detail") or data.get("message") or data.get("title") or "")
        except ValueError:
            data = None
        detail = (detail or text.strip() or str(exc.reason or ""))[:500]
        hint = {
            401: " (the session expired, or the API token is invalid, expired or lacks the permission for this call)",
            403: " (this Vikunja user may not do this here)",
            404: (" (not found, or not visible to this Vikunja user)" if "/info" not in label else
                  " (Vikunja 2.4 or later is needed: API v2)"),
            429: " (rate limited)",
        }.get(exc.code, "")
        err = VikunjaError(self._redact(f"{label}: HTTP {exc.code} {detail}{hint}"), exc.code,
                           detail=self._redact(detail))
        retry_after = exc.headers.get("Retry-After") if exc.headers else None
        if retry_after:
            try:
                err.retry_after = min(30.0, float(retry_after))  # type: ignore[attr-defined]
            except ValueError:
                pass
        return err


def _expires(token: str) -> float:
    """A JWT's ``exp`` (0 when it cannot be read: treated as expired)."""
    try:
        part = token.split(".")[1]
        return float(json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))).get("exp") or 0)
    except Exception:
        return 0.0
