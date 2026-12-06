"""Connect streaming accounts and fetch the stream URL + key automatically.

Every platform signs you in on its own website (OAuth). CastForge never sees or stores
your password – only a revocable access token, encrypted with Windows DPAPI.

  YouTube – uses the Google sign-in from Settings → YouTube & Chat
  Twitch  – device-code sign-in (you confirm a short code on twitch.tv/activate)
  Kick    – browser sign-in with PKCE
Each fetch_* returns (server_url, stream_key, account_name).
"""
from __future__ import annotations

import base64
import hashlib
import http.server
import json
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

UA = {"User-Agent": "CastForge Studio"}
KICK_REDIRECT_PORT = 53682
KICK_REDIRECT = f"http://localhost:{KICK_REDIRECT_PORT}/callback"
TWITCH_SCOPES = "channel:read:stream_key"
KICK_SCOPES = "channel:read streamkey:read"


class AccountError(Exception):
    pass


def _req(url, data=None, headers=None, method=None):
    body = urllib.parse.urlencode(data).encode() if isinstance(data, dict) else data
    h = dict(UA)
    h.update(headers or {})
    if isinstance(data, dict):
        h["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=body, headers=h, method=method or ("POST" if body is not None else "GET"))
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        txt = e.read().decode(errors="replace")
        try:
            j = json.loads(txt)
        except ValueError:
            j = {"message": txt[:300]}
        j["_status"] = e.code
        return j


# ============================================================ YouTube
def youtube_fetch(yt) -> tuple:
    """yt = youtube.YouTube (already signed in). Uses your default reusable stream."""
    j = yt._get("liveStreams", {"part": "snippet,cdn", "mine": "true", "maxResults": 50})
    items = j.get("items", [])
    if not items:
        raise AccountError("Your channel has no reusable stream yet. Open YouTube Studio → Go live once "
                           "(live streaming must be enabled), then try again.")
    items.sort(key=lambda it: not it.get("snippet", {}).get("isDefaultStream", False))
    info = items[0].get("cdn", {}).get("ingestionInfo", {})
    server, key = info.get("ingestionAddress", ""), info.get("streamName", "")
    if not (server and key):
        raise AccountError("YouTube didn't return a stream key.")
    try:
        name = yt.channel_title()
    except Exception:
        name = "YouTube"
    return server, key, name


# ============================================================ Twitch (device code flow)
def twitch_device_start(client_id: str) -> dict:
    j = _req("https://id.twitch.tv/oauth2/device", {"client_id": client_id, "scopes": TWITCH_SCOPES})
    if "device_code" not in j:
        raise AccountError(f"Twitch refused the sign-in ({j.get('message', j)}). Check the Client ID and that the "
                           f"app's Client Type is “Public”.")
    return j


def twitch_device_wait(client_id: str, start: dict, cancel: threading.Event = None) -> dict:
    """Opens twitch.tv/activate and waits until you approve. Returns the token response."""
    webbrowser.open(start["verification_uri"])
    interval = max(2, int(start.get("interval", 5)))
    end = time.time() + int(start.get("expires_in", 1800))
    while time.time() < end:
        if cancel and cancel.is_set():
            raise AccountError("Cancelled")
        time.sleep(interval)
        j = _req("https://id.twitch.tv/oauth2/token", {
            "client_id": client_id, "scopes": TWITCH_SCOPES, "device_code": start["device_code"],
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code"})
        if "access_token" in j:
            return j
        msg = str(j.get("message", ""))
        if "pending" in msg:
            continue
        if "slow_down" in msg:
            interval += 2
            continue
        raise AccountError(f"Twitch sign-in failed: {msg or j}")
    raise AccountError("The Twitch code expired – try again.")


def twitch_refresh(client_id: str, refresh_token: str) -> dict:
    j = _req("https://id.twitch.tv/oauth2/token", {"client_id": client_id, "grant_type": "refresh_token",
                                                  "refresh_token": refresh_token})
    if "access_token" not in j:
        raise AccountError("Twitch sign-in has expired – click Connect again.")
    return j


def twitch_fetch(client_id: str, access_token: str) -> tuple:
    h = {"Client-Id": client_id, "Authorization": f"Bearer {access_token}"}
    me = _req("https://api.twitch.tv/helix/users", headers=h)
    if not me.get("data"):
        raise AccountError(f"Couldn't read your Twitch account ({me.get('message', me.get('_status'))}).")
    user = me["data"][0]
    k = _req(f"https://api.twitch.tv/helix/streams/key?broadcaster_id={user['id']}", headers=h)
    if not k.get("data"):
        raise AccountError(f"Twitch didn't return a stream key ({k.get('message', k.get('_status'))}).")
    return "rtmp://live.twitch.tv/app", k["data"][0]["stream_key"], user.get("display_name") or user.get("login")


# ============================================================ Kick (OAuth 2.1 + PKCE, browser)
def kick_sign_in(client_id: str, client_secret: str, timeout: int = 300) -> dict:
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
            self.wfile.write("<h2>CastForge is connected to Kick.</h2>You can close this tab.".encode())

        def log_message(self, *a):
            pass

    try:
        srv = http.server.HTTPServer(("127.0.0.1", KICK_REDIRECT_PORT), Handler)
    except OSError:
        raise AccountError(f"Port {KICK_REDIRECT_PORT} is busy – close other apps and try again.")
    srv.timeout = 1
    webbrowser.open("https://id.kick.com/oauth/authorize?" + urllib.parse.urlencode({
        "response_type": "code", "client_id": client_id, "redirect_uri": KICK_REDIRECT, "scope": KICK_SCOPES,
        "code_challenge": challenge, "code_challenge_method": "S256", "state": state}))
    end = time.time() + timeout
    while time.time() < end and "code" not in result:
        srv.handle_request()
    srv.server_close()
    if not result.get("code"):
        raise AccountError(result.get("error") or "Kick sign-in timed out.")
    j = _req("https://id.kick.com/oauth/token", {
        "grant_type": "authorization_code", "client_id": client_id, "client_secret": client_secret,
        "redirect_uri": KICK_REDIRECT, "code_verifier": verifier, "code": result["code"]})
    if "access_token" not in j:
        raise AccountError(f"Kick sign-in failed: {j.get('message', j.get('error', j))}")
    return j


def kick_refresh(client_id: str, client_secret: str, refresh_token: str) -> dict:
    j = _req("https://id.kick.com/oauth/token", {"grant_type": "refresh_token", "client_id": client_id,
                                                "client_secret": client_secret, "refresh_token": refresh_token})
    if "access_token" not in j:
        raise AccountError("Kick sign-in has expired – click Connect again.")
    return j


def _find(obj, keys):
    """First value in nested JSON whose key is in keys."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in keys and isinstance(v, str) and v:
                return v
        for v in obj.values():
            r = _find(v, keys)
            if r:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = _find(v, keys)
            if r:
                return r
    return ""


def kick_fetch(access_token: str) -> tuple:
    j = _req("https://api.kick.com/public/v1/channels", headers={"Authorization": f"Bearer {access_token}"})
    data = j.get("data") or []
    if not data:
        raise AccountError(f"Couldn't read your Kick channel ({j.get('message', j.get('_status'))}).")
    ch = data[0]
    stream = ch.get("stream") or {}
    key = stream.get("key") or _find(ch, {"stream_key", "key"})
    server = stream.get("url") or _find(ch, {"stream_url", "ingest_url", "url"})
    if not key or not server.lower().startswith(("rtmp", "srt")):
        raise AccountError("Kick didn't return a stream URL/key. Make sure the app has the “Read stream key” "
                           "scope ticked in Kick → Settings → Developer.")
    return server, key, ch.get("slug") or "Kick"
