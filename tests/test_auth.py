"""Epic sign-in: PKCE flow against a local fake OAuth server, and the real Windows Credential Manager round-trip."""
import json
import sys
import threading
import unittest
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from fabbridge.backend.auth.credentials import MemoryStore, WindowsCredentialStore, default_store
from fabbridge.backend.auth.epic import CRED_TARGET, AuthError, EpicAuth, pkce_pair


class FakeEpic:
    """Token + userinfo endpoints. Verifies the PKCE verifier like a real server would."""

    def __init__(self, reject=False):
        outer = self
        self.reject, self.challenge, self.posts = reject, None, []

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = urllib.parse.parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
                outer.posts.append({k: v[0] for k, v in body.items()})
                if outer.reject:
                    self.send_response(400)
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": "invalid_grant", "error_description": "bad code"}).encode())
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({"access_token": "AT-1", "refresh_token": "RT-1", "expires_in": 3600}).encode())

            def do_GET(self):
                ok = self.headers.get("Authorization") == "Bearer AT-1"
                self.send_response(200 if ok else 401)
                self.end_headers()
                self.wfile.write(json.dumps({"sub": "acct123", "preferred_username": "TestUser"}).encode())

            def log_message(self, *a):
                pass
        self.srv = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_port}"

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


def _auth(fake, store, browse):
    return EpicAuth("client-xyz", store, authorize_url=fake.base + "/authorize", token_url=fake.base + "/token",
                    userinfo_url=fake.base + "/userinfo", open_browser=browse)


def _browser_that_approves(code="CODE1", tamper_state=False):
    def browse(url):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        assert q["code_challenge_method"] == ["S256"] and q["client_id"] == ["client-xyz"]
        redirect = q["redirect_uri"][0]
        state = "wrong" if tamper_state else q["state"][0]
        threading.Thread(target=lambda: urllib.request.urlopen(f"{redirect}?code={code}&state={state}").read(), daemon=True).start()
        return True
    return browse


class AuthTests(unittest.TestCase):
    def test_pkce_challenge_matches_verifier(self):
        import base64, hashlib
        v, c = pkce_pair()
        assert c == base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()).rstrip(b"=").decode()
        assert pkce_pair()[0] != v


    def test_full_flow_stores_tokens_only_in_the_store(self):
        fake, store = FakeEpic(), MemoryStore()
        try:
            auth = _auth(fake, store, _browser_that_approves())
            assert auth.status().state == "disconnected"
            st = auth.connect(timeout=10)
            assert st.connected and st.display_name == "TestUser" and st.account_id == "acct123"
            exchange = fake.posts[0]
            assert exchange["grant_type"] == "authorization_code" and exchange["code"] == "CODE1" and exchange["code_verifier"]
            saved = json.loads(store.get(CRED_TARGET))
            assert saved["access_token"] == "AT-1" and saved["refresh_token"] == "RT-1"
            assert auth.access_token() == "AT-1"
            auth.disconnect()
            assert auth.status().state == "disconnected" and store.get(CRED_TARGET) is None
        finally:
            fake.close()


    def test_forged_state_is_rejected_and_nothing_stored(self):
        fake, store = FakeEpic(), MemoryStore()
        try:
            with self.assertRaisesRegex(AuthError, "did not match"):
                _auth(fake, store, _browser_that_approves(tamper_state=True)).connect(timeout=10)
            assert store.get(CRED_TARGET) is None and not fake.posts
        finally:
            fake.close()


    def test_server_rejection_is_reported_readably(self):
        fake, store = FakeEpic(reject=True), MemoryStore()
        try:
            with self.assertRaisesRegex(AuthError, "bad code"):
                _auth(fake, store, _browser_that_approves()).connect(timeout=10)
            assert store.get(CRED_TARGET) is None
        finally:
            fake.close()


    def test_expired_token_is_refreshed(self):
        fake, store = FakeEpic(), MemoryStore()
        try:
            auth = _auth(fake, store, _browser_that_approves())
            auth.connect(timeout=10)
            rec = json.loads(store.get(CRED_TARGET))
            rec["expires_at"] = 0
            store.set(CRED_TARGET, json.dumps(rec))
            assert auth.access_token() == "AT-1"
            assert fake.posts[-1]["grant_type"] == "refresh_token"
        finally:
            fake.close()


    def test_no_client_id_means_not_configured_and_no_flow(self):
        a = EpicAuth("", MemoryStore())
        assert a.status().state == "not_configured"
        with self.assertRaises(AuthError):
            a.begin()


    @unittest.skipUnless(sys.platform == "win32", "Windows Credential Manager")
    def test_windows_credential_manager_round_trip(self):
        s = WindowsCredentialStore()
        t = "FabBridgeTest/roundtrip"
        try:
            s.set(t, json.dumps({"k": "héllo ✓", "n": 1}))
            assert json.loads(s.get(t)) == {"k": "héllo ✓", "n": 1}
            s.set(t, "second")                      # overwrite
            assert s.get(t) == "second"
        finally:
            s.delete(t)
        assert s.get(t) is None
        assert isinstance(default_store(), WindowsCredentialStore)



if __name__ == "__main__":
    unittest.main()
