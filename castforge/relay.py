"""Multistream relay.

The main FFmpeg encodes the stream once and sends it (MPEG-TS over a local TCP
socket) to this relay. The relay fans the bytes out to one small FFmpeg per
destination that just re-packages (-c copy) to RTMP/RTMPS. That gives every
platform its own status light, bitrate, auto-reconnect, and lets you switch a
destination on/off while live without touching the others.
"""
from __future__ import annotations

import re
import socket
import subprocess
import threading
import time
from collections import deque
from typing import Callable

from .engine import NO_WINDOW, Destination

BITRATE_RE = re.compile(r"bitrate=\s*([\d.]+)kbits/s")
MAX_QUEUE = 12 * 1024 * 1024  # ~10 s at 8 Mbps; older data is dropped if a platform stalls


class DestWorker:
    def __init__(self, ff: str, dest: Destination, on_status: Callable, on_log: Callable):
        self.ff, self.dest = ff, dest
        self.on_status, self.on_log = on_status, on_log
        self.q: deque = deque()
        self.qbytes = 0
        self.cv = threading.Condition()
        self.running = True
        self.proc = None
        self.state = "connecting"
        self.kbps = 0.0
        self.last_progress = 0.0
        self.last_error = ""
        self.started = 0.0
        self.dropped_bytes = 0     # data thrown away because the platform couldn't keep up
        self.reconnects = 0
        threading.Thread(target=self._run, daemon=True).start()

    def _set(self, state, info=""):
        if not self.running and state != "off":
            return  # a stopped worker's last messages must not flip it back to "live"
        self.state = state
        self.on_status(self.dest.name, state, info or self.last_error, self.kbps)

    def feed(self, data: bytes):
        with self.cv:
            self.q.append(data)
            self.qbytes += len(data)
            while self.qbytes > MAX_QUEUE and self.q:
                n = len(self.q.popleft())
                self.qbytes -= n
                self.dropped_bytes += n
            self.cv.notify()

    def stop(self):
        self.running = False
        with self.cv:
            self.cv.notify_all()
        p = self.proc
        if p and p.poll() is None:
            try:
                p.stdin.close()
                p.wait(5)
            except Exception:
                p.kill()

    def _cmd(self):
        url = self.dest.url()
        fmt = "mpegts" if url.startswith(("srt://", "udp://")) else "flv"
        a = [self.ff, "-hide_banner", "-loglevel", "warning", "-stats", "-stats_period", "1",
             "-fflags", "+genpts+discardcorrupt", "-probesize", "2M", "-analyzeduration", "1500000",
             "-f", "mpegts", "-i", "pipe:0", "-map", "0", "-c", "copy",
             "-f", fmt]
        if fmt == "flv":
            a += ["-flvflags", "no_duration_filesize"]
        return a + [url]

    def _run(self):
        backoff = 2
        while self.running:
            self._set("connecting")
            self.started = time.time()
            try:
                self.proc = subprocess.Popen(self._cmd(), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                             stderr=subprocess.PIPE, bufsize=0, creationflags=NO_WINDOW)
            except Exception as e:
                self.last_error = str(e)
                self._set("error")
                return
            threading.Thread(target=self._read_err, args=(self.proc,), daemon=True).start()
            with self.cv:            # start from fresh data
                self.q.clear()
                self.qbytes = 0
            while self.running and self.proc.poll() is None:
                with self.cv:
                    while self.running and not self.q:
                        self.cv.wait(0.5)
                        if self.proc.poll() is not None:
                            break
                    chunks = list(self.q)
                    self.q.clear()
                    self.qbytes = 0
                try:
                    for c in chunks:
                        self.proc.stdin.write(c)
                except Exception:
                    break
            if not self.running:
                return
            try:
                self.proc.kill()
            except Exception:
                pass
            self.reconnects += 1
            ran = time.time() - self.started
            backoff = 2 if ran > 30 else min(30, backoff * 2)
            self.kbps = 0
            self._set("reconnecting", f"retrying in {backoff}s – {self.last_error}")
            end = time.time() + backoff
            while self.running and time.time() < end:
                time.sleep(0.2)

    def _read_err(self, proc):
        buf = b""
        while True:
            chunk = proc.stderr.read(4096)
            if not chunk:
                break
            buf += chunk
            parts = re.split(rb"[\r\n]", buf)
            buf = parts.pop()
            for raw in parts:
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                m = BITRATE_RE.search(line)
                if m and "time=" in line:
                    self.kbps = float(m.group(1))
                    self.last_progress = time.time()
                    if self.state != "live":
                        self.last_error = ""
                    self._set("live")
                elif "frame=" not in line:
                    key = self.dest.key
                    clean = line.replace(key, "****") if key and len(key) > 3 else line
                    self.last_error = clean[-160:]
                    self.on_log(f"[{self.dest.name}] {clean}")


class Relay:
    def __init__(self, ff: str, on_status: Callable[[str, str, str, float], None],
                 on_log: Callable[[str], None] = lambda l: None):
        self.ff = ff
        self.on_status, self.on_log = on_status, on_log
        self.workers: dict = {}
        self.lock = threading.Lock()
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
        self.port = self.sock.getsockname()[1]
        self.running = True
        self.bytes_in = 0
        self.connected = False
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while self.running:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._pump, args=(conn,), daemon=True).start()

    def _pump(self, conn):
        self.connected = True
        try:
            while self.running:
                data = conn.recv(256 * 1024)
                if not data:
                    break
                self.bytes_in += len(data)
                with self.lock:
                    workers = list(self.workers.values())
                for w in workers:
                    w.feed(data)
        except OSError:
            pass
        finally:
            self.connected = False
            conn.close()

    def set_destinations(self, dests):
        """Start/stop per-platform workers to match the enabled destinations."""
        want = {d.url(): d for d in dests if d.enabled and d.server.strip() and d.key.strip()}
        with self.lock:
            for url in list(self.workers):
                if url not in want:
                    w = self.workers.pop(url)
                    threading.Thread(target=w.stop, daemon=True).start()
                    self.on_status(w.dest.name, "off", "", 0)
            for url, d in want.items():
                if url not in self.workers:
                    self.workers[url] = DestWorker(self.ff, d, self.on_status, self.on_log)

    def health(self):
        """{name: (state, dropped_bytes, reconnects)} for the auto-fix watchdog."""
        with self.lock:
            return {w.dest.name: (w.state, w.dropped_bytes, w.reconnects) for w in self.workers.values()}

    def status(self):
        with self.lock:
            return {w.dest.name: (w.state, w.kbps, w.last_error) for w in self.workers.values()}

    def close(self):
        self.running = False
        try:
            self.sock.close()
        except OSError:
            pass
        with self.lock:
            workers = list(self.workers.values())
            self.workers.clear()
        for w in workers:
            w.stop()
