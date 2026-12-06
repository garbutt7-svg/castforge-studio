"""Background YouTube upload queue (GUI-free)."""
from __future__ import annotations

import os
import queue
import threading
import time
from collections import defaultdict

from .youtube import YouTubeError


class UploadJob:
    def __init__(self, path: str, kind: str, title: str):
        self.path, self.kind, self.title = path, kind, title
        self.status = "queued"
        self.progress = 0.0
        self.video_id = ""
        self.error = ""
        self.cancel = threading.Event()


def render_title(template: str, path: str, kind: str) -> str:
    vals = defaultdict(str, date=time.strftime("%Y-%m-%d"), time=time.strftime("%H:%M"),
                       kind=kind, file=os.path.splitext(os.path.basename(path))[0])
    try:
        return template.format_map(vals).strip() or os.path.basename(path)
    except (ValueError, IndexError):
        return template


class UploadManager:
    def __init__(self, get_yt, get_settings, on_change=lambda: None):
        self.get_yt, self.get_settings, self.on_change = get_yt, get_settings, on_change
        self.jobs: list = []
        self.q: "queue.Queue[UploadJob]" = queue.Queue()
        threading.Thread(target=self._worker, daemon=True).start()

    def add(self, path: str, kind: str) -> UploadJob:
        s = self.get_settings()
        tmpl = s.yt_title_short if kind in ("vertical", "short") else s.yt_title_main
        if kind in ("vertical", "short") and "#shorts" not in tmpl.lower():
            tmpl += " #Shorts"
        job = UploadJob(path, kind, render_title(tmpl, path, kind))
        self.jobs.append(job)
        self.q.put(job)
        self.on_change()
        return job

    def retry(self, job: UploadJob):
        if job.status in ("failed", "cancelled"):
            job.status, job.error, job.progress = "queued", "", 0
            job.cancel.clear()
            self.q.put(job)
            self.on_change()

    def _worker(self):
        while True:
            job = self.q.get()
            if job.cancel.is_set():
                job.status = "cancelled"
                self.on_change()
                continue
            yt = self.get_yt()
            if not yt:
                job.status, job.error = "failed", "Not connected to YouTube (Settings → YouTube)."
                self.on_change()
                continue
            s = self.get_settings()
            job.status = "uploading"
            self.on_change()

            def prog(done, total, job=job):
                job.progress = 100.0 * done / max(1, total)
                self.on_change()
            try:
                job.video_id = yt.upload(job.path, job.title, s.yt_description,
                                         [t for t in s.yt_tags.split(",")], s.yt_privacy,
                                         progress=prog, cancel=job.cancel)
                job.status, job.progress = "done", 100.0
            except (YouTubeError, OSError) as e:
                job.status, job.error = ("cancelled" if job.cancel.is_set() else "failed"), str(e)
            except Exception as e:
                job.status, job.error = "failed", f"{type(e).__name__}: {e}"
            self.on_change()
