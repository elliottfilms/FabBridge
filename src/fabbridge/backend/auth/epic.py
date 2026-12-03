"""Epic Games account connection: OAuth 2.0 authorization-code flow with PKCE in the user's own browser.

What this is and is not (see documentation/epic-account-report.md):

* It signs the user in through Epic's own login page in the system browser. FabBridge never sees the password.
* It needs an OAuth *client id* that the USER registers for themselves in the Epic Developer Portal (Product Settings,
  Clients). FabBridge ships none: borrowing another application's id would be impersonation.
* The result is an access/refresh token for the user's Epic *identity* (basic profile). Epic documents no scope or
  endpoint that exposes the Fab library, ownership or downloads to third parties, so this does NOT unlock Fab
  downloads; the UI says exactly that.
* Endpoints below follow Epic's published EOS Web API for OAuth 2.0 and have not been exercised against Epic's live
  servers in this build (no client id was available); the whole flow is tested against a local fake server.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer

from .credentials import CredentialError, default_store

log = logging.getLogger(__name__)

# The OAuth client belongs to the APPLICATION, not to each user. Epic requires the app's developer to register it once
# in the Epic Developer Portal; a public client id (used with PKCE, so no secret) is then shipped with the app and end
# users just sign in. FabBridge's author sets it here (or via FABBRIDGE_EPIC_CLIENT_ID); it is empty until that
# one-time registration has been done. Never copy another application's id.
BUILTIN_CLIENT_ID = ""


def resolve_client_id(user_setting: str = "") -> str:
    import os
    return (user_setting or os.environ.get("FABBRIDGE_EPIC_CLIENT_ID") or BUILTIN_CLIENT_ID).strip()


AUTHORIZE_URL = "https://www.epicgames.com/id/authorize"
TOKEN_URL = "https://api.epicgames.dev/epic/oauth/v2/token"
USERINFO_URL = "https://api.epicgames.dev/epic/oauth/v2/userInfo"
SCOPE = "basic_profile"
CRED_TARGET = "FabBridge/EpicGames"
PAGE = ("<html><head><meta charset='utf-8'><title>FabBridge</title></head><body style='font-family:Segoe UI,sans-serif;"
        "background:#121316;color:#e6e8ec;display:flex;align-items:center;justify-content:center;height:100vh'>"
        "<div><h2>{title}</h2><p>{body}</p></div></body></html>")


class AuthError(Exception):
    """Readable message for the user."""


@dataclass
class AccountStatus:
    state: str                   # 'disconnected' | 'connected' | 'expired' | 'not_configured'
    display_name: str = ""
    account_id: str = ""
    detail: str = ""

    @property
    def connected(self) -> bool:
        return self.state == "connected"


def pkce_pair() -> tuple[str, str]:
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(48)).rstrip(b"=").decode()
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


class _Callback(BaseHTTPRequestHandler):
    def do_GET(self):                                   # noqa: N802 (stdlib name)
        parsed = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(parsed.query)
        if parsed.path != "/callback":
            self.send_response(404)
            self.end_headers()
            return
        self.server.result = {k: v[0] for k, v in q.items()}
        ok = "code" in q and "error" not in q
        reason = (q.get("error_description") or q.get("error") or ["unknown"])[0]
        body = PAGE.format(title="Connected" if ok else "Sign-in failed",
                           body="You can close this tab and return to FabBridge." if ok else "Epic reported: " + reason)
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
        self.server.done.set()

    def log_message(self, *a):                          # keep codes out of any log
        pass


class EpicAuth:
    def __init__(self, client_id: str = "", store=None, opener=None, authorize_url: str = AUTHORIZE_URL,
                 token_url: str = TOKEN_URL, userinfo_url: str = USERINFO_URL, open_browser=webbrowser.open,
                 client_secret: str = ""):
        self.client_id = client_id.strip()
        self.client_secret = client_secret
        self.store = store or default_store()
        self.opener = opener or urllib.request.urlopen
        self.authorize_url, self.token_url, self.userinfo_url = authorize_url, token_url, userinfo_url
        self.open_browser = open_browser

    # ------------------------------------------------------------------ state
    def _load(self) -> dict | None:
        try:
            raw = self.store.get(CRED_TARGET)
        except Exception as exc:
            log.warning("Could not read the credential store: %s", exc)
            return None
        try:
            return json.loads(raw) if raw else None
        except json.JSONDecodeError:
            return None

    def status(self) -> AccountStatus:
        if not self.client_id:
            return AccountStatus("not_configured",
                                 detail="Add your own Epic OAuth client id in Settings > Providers to enable sign-in.")
        t = self._load()
        if not t:
            return AccountStatus("disconnected")
        if t.get("expires_at", 0) < time.time() and not t.get("refresh_token"):
            return AccountStatus("expired", t.get("display_name", ""), t.get("account_id", ""), "Session expired; reconnect.")
        return AccountStatus("connected", t.get("display_name", ""), t.get("account_id", ""))

    def disconnect(self) -> None:
        self.store.delete(CRED_TARGET)

    # ------------------------------------------------------------------ flow
    def begin(self, port: int = 0) -> tuple[str, "PendingLogin"]:
        if not self.client_id:
            raise AuthError("No Epic OAuth client id is configured (Settings > Providers).")
        verifier, challenge = pkce_pair()
        state = secrets.token_urlsafe(24)
        srv = HTTPServer(("127.0.0.1", port), _Callback)
        srv.result, srv.done = None, threading.Event()
        redirect = f"http://127.0.0.1:{srv.server_port}/callback"
        threading.Thread(target=srv.serve_forever, daemon=True, name="epic-callback").start()
        url = self.authorize_url + "?" + urllib.parse.urlencode({
            "client_id": self.client_id, "response_type": "code", "scope": SCOPE, "redirect_uri": redirect,
            "state": state, "code_challenge": challenge, "code_challenge_method": "S256"})
        return url, PendingLogin(self, srv, state, verifier, redirect)

    def connect(self, timeout: float = 300.0) -> AccountStatus:
        """Blocking: open the browser, wait for the redirect, exchange the code, store the tokens."""
        url, pending = self.begin()
        try:
            if not self.open_browser(url):
                log.warning("No browser could be opened automatically")
            return pending.wait(timeout)
        finally:
            pending.close()

    def _post(self, url: str, data: dict) -> dict:
        body = urllib.parse.urlencode(data).encode()
        headers = {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"}
        if self.client_secret:
            headers["Authorization"] = "Basic " + base64.b64encode(f"{self.client_id}:{self.client_secret}".encode()).decode()
        req = urllib.request.Request(url, body, headers, method="POST")
        try:
            with self.opener(req, timeout=20) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                j = json.loads(e.read().decode("utf-8"))
                detail = j.get("error_description") or j.get("errorMessage") or j.get("error") or ""
            except Exception:
                pass
            raise AuthError(f"Epic rejected the request (HTTP {e.code}){': ' + detail if detail else ''}") from e
        except (urllib.error.URLError, OSError, json.JSONDecodeError) as e:
            raise AuthError(f"Could not reach Epic: {getattr(e, 'reason', e)}") from e

    def _save(self, tok: dict, old: dict | None = None) -> None:
        old = old or {}
        rec = {"access_token": tok.get("access_token", ""), "refresh_token": tok.get("refresh_token") or old.get("refresh_token", ""),
               "expires_at": time.time() + float(tok.get("expires_in", 3600)) - 30,
               "account_id": tok.get("account_id") or old.get("account_id", ""),
               "display_name": tok.get("display_name") or old.get("display_name", "")}
        try:
            self.store.set(CRED_TARGET, json.dumps(rec))
        except CredentialError as exc:
            raise AuthError(f"Signed in, but the token could not be stored securely: {exc}") from exc

    def access_token(self) -> str | None:
        """A valid access token (refreshing if needed), or None."""
        t = self._load()
        if not t:
            return None
        if t.get("expires_at", 0) > time.time() and t.get("access_token"):
            return t["access_token"]
        if not t.get("refresh_token"):
            return None
        tok = self._post(self.token_url, {"grant_type": "refresh_token", "refresh_token": t["refresh_token"],
                                          "client_id": self.client_id, "scope": SCOPE})
        self._save(tok, t)
        return tok.get("access_token")

    def refresh_profile(self) -> None:
        tok = self.access_token()
        if not tok:
            raise AuthError("Not connected.")
        req = urllib.request.Request(self.userinfo_url, headers={"Authorization": f"Bearer {tok}", "Accept": "application/json"})
        try:
            with self.opener(req, timeout=20) as r:
                info = json.loads(r.read().decode("utf-8"))
        except (urllib.error.URLError, OSError, json.JSONDecodeError) as e:
            raise AuthError(f"Could not read the Epic profile: {getattr(e, 'reason', e)}") from e
        t = self._load() or {}
        t["display_name"] = info.get("preferred_username") or info.get("displayName") or info.get("name") or t.get("display_name", "")
        t["account_id"] = info.get("sub") or info.get("account_id") or t.get("account_id", "")
        self.store.set(CRED_TARGET, json.dumps(t))


class PendingLogin:
    def __init__(self, auth: EpicAuth, srv: HTTPServer, state: str, verifier: str, redirect: str):
        self.auth, self.srv, self.state, self.verifier, self.redirect = auth, srv, state, verifier, redirect

    def wait(self, timeout: float = 300.0) -> AccountStatus:
        if not self.srv.done.wait(timeout):
            raise AuthError("Sign-in timed out. Press Connect to try again.")
        r = self.srv.result or {}
        if r.get("state") != self.state:                # protects against a forged redirect
            raise AuthError("Sign-in was rejected: the response did not match this request.")
        if "error" in r or "code" not in r:
            raise AuthError("Epic reported: " + (r.get("error_description") or r.get("error") or "no authorization code"))
        tok = self.auth._post(self.auth.token_url, {"grant_type": "authorization_code", "code": r["code"],
                                                    "redirect_uri": self.redirect, "client_id": self.auth.client_id,
                                                    "code_verifier": self.verifier, "scope": SCOPE})
        if not tok.get("access_token"):
            raise AuthError("Epic returned no access token.")
        self.auth._save(tok)
        try:
            self.auth.refresh_profile()
        except AuthError as exc:                        # the sign-in itself worked; the profile is a nicety
            log.warning("%s", exc)
        return self.auth.status()

    def close(self) -> None:
        try:
            self.srv.shutdown()
            self.srv.server_close()
        except Exception:
            pass
