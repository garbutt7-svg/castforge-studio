"""Upload speed test (uses Cloudflare's public speed-test upload endpoint)."""
from __future__ import annotations

import os
import time
import urllib.request

ENDPOINT = "https://speed.cloudflare.com/__up"


def upload_mbps(total_mb: int = 24, progress=lambda pct: None) -> float:
    """Uploads a few chunks of random data; returns the best sustained Mbps seen."""
    chunk = os.urandom(4 * 1024 * 1024)
    results = []
    n = max(2, total_mb // 4)
    for i in range(n):
        req = urllib.request.Request(ENDPOINT, data=chunk, method="POST",
                                     headers={"Content-Type": "application/octet-stream",
                                              "User-Agent": "CastForge speed test"})
        t0 = time.perf_counter()
        with urllib.request.urlopen(req, timeout=60) as r:
            r.read()
        dt = time.perf_counter() - t0
        results.append(len(chunk) * 8 / dt / 1e6)
        progress((i + 1) / n * 100)
    results.sort()
    return results[len(results) // 2] if len(results) < 3 else sum(results[1:]) / (len(results) - 1)


def required_mbps(stream_kbps: int, audio_kbps: int, destinations: int) -> float:
    return (stream_kbps + audio_kbps) * max(1, destinations) / 1000 * 1.3  # 30% headroom
