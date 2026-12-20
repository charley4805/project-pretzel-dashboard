"""scripts/gmail_token.py: the loopback OAuth flow that mints a new GMAIL_REFRESH_TOKEN."""
import io
import json
import threading
import time
import urllib.parse
import urllib.request

from scripts import gmail_token as gt


def test_consent_url_asks_for_offline_access_and_every_scope():
    verifier, challenge = gt.pkce_pair()
    url = gt.auth_url("cid", "http://127.0.0.1:8765/", "st", challenge, "admin@projectpretzel.org")
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
    assert q["access_type"] == "offline" and q["prompt"] == "consent"   # else no refresh token comes back
    assert set(q["scope"].split()) == set(gt.SCOPES)
    assert q["code_challenge_method"] == "S256" and q["code_challenge"] == challenge and len(verifier) >= 43


def test_the_code_is_exchanged_with_the_verifier():
    sent = {}

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def opener(req, timeout):
        sent.update(dict(urllib.parse.parse_qsl(req.data.decode())))
        return Resp(json.dumps({"refresh_token": "1//new", "scope": " ".join(gt.SCOPES)}).encode())

    out = gt.exchange("abc", "cid", "secret", "http://127.0.0.1:8765/", "ver", opener=opener)
    assert out["refresh_token"] == "1//new"
    assert sent["code_verifier"] == "ver" and sent["grant_type"] == "authorization_code"


def test_the_local_listener_returns_the_code_and_rejects_a_foreign_state():
    port = 18765

    def hit(state):
        time.sleep(0.3)
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/?state={state}&code=xyz", timeout=5)
        except Exception:
            pass

    threading.Thread(target=hit, args=("good",)).start()
    assert gt.wait_for_code(port, "good", timeout=10) == "xyz"
    threading.Thread(target=hit, args=("evil",)).start()
    try:
        gt.wait_for_code(port, "good", timeout=10)
        raise AssertionError("a foreign state must not be accepted")
    except SystemExit as exc:
        assert "state mismatch" in str(exc)
