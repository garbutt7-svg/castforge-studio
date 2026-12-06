"""Merged live chat: Twitch (anonymous IRC, read-only) + YouTube (via your sign-in)."""
from __future__ import annotations

import random
import re
import socket
import threading
import time
from typing import Callable

TAG_RE = re.compile(r"^@(\S+) :(\S+?)!\S+ PRIVMSG #\S+ :(.*)$")


class TwitchChat:
    def __init__(self, channel: str, on_message: Callable[[str, str, str, str], None],
                 on_status: Callable[[str], None] = lambda s: None):
        self.channel = channel.strip().lstrip("#").lower()
        self.on_message, self.on_status = on_message, on_status
        self.running = True
        self.sock = None
        threading.Thread(target=self._run, daemon=True).start()

    def stop(self):
        self.running = False
        try:
            self.sock and self.sock.close()
        except OSError:
            pass

    def _run(self):
        backoff = 2
        while self.running:
            try:
                self.sock = socket.create_connection(("irc.chat.twitch.tv", 6667), timeout=30)
                nick = f"justinfan{random.randint(10000, 99999)}"
                for line in ("CAP REQ :twitch.tv/tags", "PASS SCHMOOPIIE", f"NICK {nick}", f"JOIN #{self.channel}"):
                    self.sock.sendall((line + "\r\n").encode())
                self.on_status(f"Twitch: connected to #{self.channel}")
                backoff = 2
                buf = b""
                self.sock.settimeout(360)
                while self.running:
                    data = self.sock.recv(4096)
                    if not data:
                        break
                    buf += data
                    *lines, buf = buf.split(b"\r\n")
                    for raw in lines:
                        line = raw.decode("utf-8", "replace")
                        if line.startswith("PING"):
                            self.sock.sendall(b"PONG :tmi.twitch.tv\r\n")
                            continue
                        m = TAG_RE.match(line)
                        if m:
                            tags = dict(t.split("=", 1) for t in m.group(1).split(";") if "=" in t)
                            name = tags.get("display-name") or m.group(2)
                            self.on_message("Twitch", name, m.group(3), tags.get("color") or "#a970ff")
            except OSError as e:
                if self.running:
                    self.on_status(f"Twitch: disconnected ({e}); retrying")
            if self.running:
                time.sleep(backoff)
                backoff = min(60, backoff * 2)


class YouTubeChat:
    """Polls liveChatMessages. Note: each poll uses YouTube API quota (default 10,000/day)."""

    def __init__(self, yt, on_message, on_status=lambda s: None, min_interval: float = 8.0):
        self.yt, self.on_message, self.on_status = yt, on_message, on_status
        self.min_interval = min_interval
        self.running = True
        threading.Thread(target=self._run, daemon=True).start()

    def stop(self):
        self.running = False

    def _run(self):
        chat_id, token, first = "", "", True
        while self.running:
            try:
                if not chat_id:
                    chat_id = self.yt.active_chat_id()
                    if not chat_id:
                        self.on_status("YouTube: no active live broadcast yet – checking again in 30 s")
                        self._sleep(30)
                        continue
                    self.on_status("YouTube: connected to live chat")
                msgs, token, poll = self.yt.chat_messages(chat_id, token)
                if not first:  # skip the backlog on connect
                    for author, text in msgs:
                        self.on_message("YouTube", author, text, "#ff4e45")
                first = False
                self._sleep(max(self.min_interval, poll / 1000))
            except Exception as e:
                self.on_status(f"YouTube chat: {e}")
                chat_id, token, first = "", "", True
                self._sleep(30)

    def _sleep(self, secs):
        end = time.time() + secs
        while self.running and time.time() < end:
            time.sleep(0.5)
