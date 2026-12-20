"""
Mint a new GMAIL_REFRESH_TOKEN for the dashboard's mailbox, on your own computer.

    cd backend
    GMAIL_CLIENT_ID=... GMAIL_CLIENT_SECRET=... python -m scripts.gmail_token

It opens Google's consent page in your browser. Sign in as the mailbox the dashboard reads
(admin@projectpretzel.org) and allow access; the new refresh token is printed in this terminal.
Paste it into Railway (project-pretzel-dashboard → Variables → GMAIL_REFRESH_TOKEN) and redeploy.

Why it stopped working ("invalid_grant" in the logs), most likely first:
  * The OAuth consent screen is External and in "Testing": Google expires those refresh
    tokens after 7 days. Make it Internal (Workspace accounts only) or publish it, then
    mint a new token with this script.
  * The mailbox password changed, or access was removed at myaccount.google.com/permissions.
  * The token went unused for 6 months.

Requirements: the OAuth client (Google Cloud → APIs & Services → Credentials) must be of type
"Desktop app", which allows the http://127.0.0.1 redirect this script listens on. A "Web
application" client works only if http://127.0.0.1:8765/ is in its authorized redirect URIs.

Scopes: read + label (gmail.modify, gmail.readonly) for the support inbox and reply detection,
and gmail.send so the agents can send replies, cold email and alert emails.

Uses only the standard library. Nothing is stored; the token goes to your terminal only.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import http.server
import json
import os
import secrets
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from typing import Dict, Optional, Tuple

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPES = ("https://www.googleapis.com/auth/gmail.modify",
          "https://www.googleapis.com/auth/gmail.readonly",
          "https://www.googleapis.com/auth/gmail.send")


def pkce_pair() -> Tuple[str, str]:
    verifier = secrets.token_urlsafe(64)[:96]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def auth_url(client_id: str, redirect_uri: str, state: str, challenge: str, login_hint: Optional[str]) -> str:
    params = {"client_id": client_id, "redirect_uri": redirect_uri, "response_type": "code",
              "scope": " ".join(SCOPES), "state": state, "code_challenge": challenge,
              "code_challenge_method": "S256",
              # offline + consent: Google only returns a refresh token on a fresh consent
              "access_type": "offline", "prompt": "consent"}
    if login_hint:
        params["login_hint"] = login_hint
    return f"{AUTH_URL}?{urllib.parse.urlencode(params)}"


def exchange(code: str, client_id: str, client_secret: str, redirect_uri: str, verifier: str,
             opener=urllib.request.urlopen) -> Dict[str, str]:
    body = urllib.parse.urlencode({"code": code, "client_id": client_id, "client_secret": client_secret,
                                   "redirect_uri": redirect_uri, "grant_type": "authorization_code",
                                   "code_verifier": verifier}).encode()
    req = urllib.request.Request(TOKEN_URL, data=body, headers={"Content-Type": "application/x-www-form-urlencoded"})
    with opener(req, timeout=30) as resp:
        return json.loads(resp.read().decode())


def wait_for_code(port: int, state: str, timeout: int = 300) -> str:
    """Serve one request on 127.0.0.1:port and return the ?code= Google redirects back with."""
    result: Dict[str, str] = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - http.server API
            q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.path).query))
            if q.get("state") != state:
                result["error"] = "state mismatch (an old or foreign redirect); run the script again"
            elif "error" in q:
                result["error"] = f"Google refused: {q['error']}"
            else:
                result["code"] = q.get("code", "")
            ok = "code" in result
            self.send_response(200 if ok else 400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(("Done. You can close this tab and go back to the terminal." if ok
                              else f"Failed: {result.get('error')}").encode())

        def log_message(self, *args) -> None:  # keep the terminal clean
            pass

    server = http.server.HTTPServer(("127.0.0.1", port), Handler)
    server.timeout = timeout
    thread = threading.Thread(target=server.handle_request, daemon=True)
    thread.start()
    thread.join(timeout + 5)
    server.server_close()
    if "code" not in result:
        raise SystemExit(result.get("error") or "No answer from the browser within 5 minutes")
    return result["code"]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Mint a new GMAIL_REFRESH_TOKEN (see the module docstring).")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--login-hint", default="admin@projectpretzel.org", help="mailbox to sign in as")
    ap.add_argument("--no-browser", action="store_true", help="print the URL instead of opening a browser")
    args = ap.parse_args(argv)

    client_id = os.getenv("GMAIL_CLIENT_ID", "").strip()
    client_secret = os.getenv("GMAIL_CLIENT_SECRET", "").strip()
    if not client_id or not client_secret:
        print("Set GMAIL_CLIENT_ID and GMAIL_CLIENT_SECRET (the same values the dashboard uses).", file=sys.stderr)
        return 2

    redirect_uri = f"http://127.0.0.1:{args.port}/"
    state = secrets.token_urlsafe(16)
    verifier, challenge = pkce_pair()
    url = auth_url(client_id, redirect_uri, state, challenge, args.login_hint)
    print("Open this URL and sign in as the dashboard's mailbox:\n\n  " + url + "\n")
    if not args.no_browser:
        webbrowser.open(url)
    code = wait_for_code(args.port, state)
    try:
        tokens = exchange(code, client_id, client_secret, redirect_uri, verifier)
    except urllib.error.HTTPError as exc:
        print(f"Token exchange failed ({exc.code}): {exc.read().decode()[:300]}", file=sys.stderr)
        return 1
    refresh = tokens.get("refresh_token")
    if not refresh:
        print("Google returned no refresh token. Remove the app at myaccount.google.com/permissions "
              "and run this again.", file=sys.stderr)
        return 1
    granted = set(tokens.get("scope", "").split())
    missing = [s.rsplit("/", 1)[-1] for s in SCOPES if s not in granted]
    print("New GMAIL_REFRESH_TOKEN (keep it secret; paste it into Railway, not into chat):\n")
    print(f"  {refresh}\n")
    if missing:
        print(f"Warning: these scopes were not granted: {', '.join(missing)}. Sending or labeling may not work.")
    else:
        print("Granted: read, label and send.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
