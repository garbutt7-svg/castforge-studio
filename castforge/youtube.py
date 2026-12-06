"""YouTube: sign-in (OAuth, PKCE loopback), resumable uploads and live chat.

Uses only the standard library. You supply your own OAuth client
(client_secret.json, type "Desktop app") from Google Cloud Console.
"""
from __future__ import annotations

import base64
import hashlib
import http.client
import http.server
import json
import os
import secrets
import socket
import threading
import time
import urllib.parse
import urllib.request
import webbrowser

SCOPES = "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly"
API = "https://www.googleapis.com/youtube/v3"
TOKEN_URL = "https://oauth2.googleapis.com/token"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
CHUNK = 8 * 1024 * 1024  # multiple of 256 KiB


class YouTubeError(Exception):
    pass


def _client(path: str):
    with open(path, encoding="utf-8") as f:
        j = json.load(f)
    c = j.get("installed") or j.get("web")
    if not c:
        raise YouTubeError("That isn't an OAuth client file. Create a 'Desktop app' OAuth client and download its JSON.")
    return c["client_id"], c.get("client_secret", "")


def _post_form(url, data):
    req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode(), method="POST",
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise YouTubeError(f"{e.code}: {e.read().decode(errors='replace')[:300]}")


def sign_in(client_secret_path: str, timeout: int = 300) -> str:
    """Opens the browser for Google sign-in, returns a refresh token."""
    cid, csec = _client(client_secret_path)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    state = secrets.token_urlsafe(16)
    result = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if q.get("state", [""])[0] == state:
                result["code"] = q.get("code", [""])[0]
                result["error"] = q.get("error", [""])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write("<h2>CastForge is connected to YouTube.</h2>You can close this tab.".encode())

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    srv.timeout = 1
    redirect = f"http://127.0.0.1:{srv.server_port}"
    url = AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": cid, "redirect_uri": redirect, "response_type": "code", "scope": SCOPES,
        "access_type": "offline", "prompt": "consent", "state": state,
        "code_challenge": challenge, "code_challenge_method": "S256"})
    webbrowser.open(url)
    end = time.time() + timeout
    while time.time() < end and "code" not in result:
        srv.handle_request()
    srv.server_close()
    if not result.get("code"):
        raise YouTubeError(result.get("error") or "Sign-in timed out.")
    tok = _post_form(TOKEN_URL, {"client_id": cid, "client_secret": csec, "code": result["code"],
                                 "code_verifier": verifier, "redirect_uri": redirect,
                                 "grant_type": "authorization_code"})
    if "refresh_token" not in tok:
        raise YouTubeError("Google didn't return a refresh token. Remove CastForge from your Google account's "
                           "third-party access and try again.")
    return tok["refresh_token"]


class YouTube:
    def __init__(self, client_secret_path: str, refresh_token: str):
        self.cid, self.csec = _client(client_secret_path)
        self.refresh_token = refresh_token
        self._access = ""
        self._exp = 0.0
        self.lock = threading.Lock()

    def access_token(self) -> str:
        with self.lock:
            if time.time() > self._exp - 60:
                tok = _post_form(TOKEN_URL, {"client_id": self.cid, "client_secret": self.csec,
                                             "refresh_token": self.refresh_token, "grant_type": "refresh_token"})
                self._access = tok["access_token"]
                self._exp = time.time() + int(tok.get("expires_in", 3600))
            return self._access

    def _get(self, path, params):
        url = f"{API}/{path}?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {self.access_token()}"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            raise YouTubeError(f"{e.code}: {e.read().decode(errors='replace')[:300]}")

    def channel_title(self) -> str:
        j = self._get("channels", {"part": "snippet", "mine": "true"})
        items = j.get("items", [])
        return items[0]["snippet"]["title"] if items else "(no channel)"

    # ---------------------------------------------------------------- upload
    def upload(self, path: str, title: str, description: str = "", tags=None, privacy: str = "private",
               category: str = "20", progress=lambda done, total: None, cancel: threading.Event = None) -> str:
        total = os.path.getsize(path)
        meta = {"snippet": {"title": title[:100], "description": description[:4900],
                            "tags": [t.strip() for t in (tags or []) if t.strip()][:30], "categoryId": category},
                "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False}}
        body = json.dumps(meta).encode()
        conn = http.client.HTTPSConnection("www.googleapis.com", timeout=60)
        conn.request("POST", "/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status", body, {
            "Authorization": f"Bearer {self.access_token()}", "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Length": str(total), "X-Upload-Content-Type": "video/*"})
        r = conn.getresponse()
        data = r.read()
        if r.status != 200:
            raise YouTubeError(f"Upload start failed {r.status}: {data.decode(errors='replace')[:300]}")
        session_url = urllib.parse.urlparse(r.getheader("Location"))
        conn.close()
        sent, retries = 0, 0
        with open(path, "rb") as f:
            while sent < total:
                if cancel and cancel.is_set():
                    raise YouTubeError("Cancelled")
                f.seek(sent)
                chunk = f.read(CHUNK)
                end = sent + len(chunk) - 1
                try:
                    c = http.client.HTTPSConnection(session_url.netloc, timeout=120)
                    c.request("PUT", session_url.path + "?" + session_url.query, chunk, {
                        "Authorization": f"Bearer {self.access_token()}", "Content-Length": str(len(chunk)),
                        "Content-Range": f"bytes {sent}-{end}/{total}"})
                    resp = c.getresponse()
                    rbody = resp.read()
                    c.close()
                except (OSError, http.client.HTTPException):
                    resp, rbody = None, b""
                if resp is not None and resp.status in (200, 201):
                    progress(total, total)
                    return json.loads(rbody).get("id", "")
                if resp is not None and resp.status == 308:
                    rng = resp.getheader("Range")
                    sent = int(rng.split("-")[1]) + 1 if rng else 0
                    retries = 0
                    progress(sent, total)
                    continue
                if resp is not None and resp.status < 500 and resp.status not in (408, 429):
                    raise YouTubeError(f"Upload failed {resp.status}: {rbody.decode(errors='replace')[:300]}")
                retries += 1
                if retries > 8:
                    raise YouTubeError("Upload kept failing; it will need retrying.")
                time.sleep(min(60, 2 ** retries))
                sent = self._query_offset(session_url, total)
        raise YouTubeError("Upload ended unexpectedly.")

    def _query_offset(self, session_url, total) -> int:
        try:
            c = http.client.HTTPSConnection(session_url.netloc, timeout=60)
            c.request("PUT", session_url.path + "?" + session_url.query, b"", {
                "Authorization": f"Bearer {self.access_token()}", "Content-Range": f"bytes */{total}",
                "Content-Length": "0"})
            r = c.getresponse()
            r.read()
            rng = r.getheader("Range")
            return int(rng.split("-")[1]) + 1 if rng else 0
        except Exception:
            return 0

    # ---------------------------------------------------------------- live chat
    def active_chat_id(self) -> str:
        j = self._get("liveBroadcasts", {"part": "snippet", "broadcastStatus": "active", "mine": "true"})
        for it in j.get("items", []):
            cid = it.get("snippet", {}).get("liveChatId")
            if cid:
                return cid
        return ""

    def chat_messages(self, chat_id: str, page_token: str = ""):
        params = {"liveChatId": chat_id, "part": "snippet,authorDetails", "maxResults": 200}
        if page_token:
            params["pageToken"] = page_token
        j = self._get("liveChat/messages", params)
        msgs = [(it["authorDetails"].get("displayName", "?"), it["snippet"].get("displayMessage", ""))
                for it in j.get("items", [])]
        return msgs, j.get("nextPageToken", ""), int(j.get("pollingIntervalMillis", 5000))


def internet_ok() -> bool:
    try:
        socket.create_connection(("www.googleapis.com", 443), timeout=5).close()
        return True
    except OSError:
        return False
