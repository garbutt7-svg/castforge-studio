"""Updates: install a new CastForge-Setup-x.y.z.exe, either one you browse to, or one
found automatically from a GitHub repo's releases, a manifest URL or a shared folder."""
from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.request

from . import __version__

UA = {"User-Agent": f"CastForge/{__version__}"}
SETUP_RE = re.compile(r"CastForge[-_ ]Setup[-_ ]v?(\d+(?:\.\d+){1,3})\.exe$", re.I)


def parse_version(v: str) -> tuple:
    nums = re.findall(r"\d+", v or "")
    return tuple(int(n) for n in nums[:4]) + (0,) * (4 - len(nums[:4]))


def is_newer(candidate: str, current: str = __version__) -> bool:
    return parse_version(candidate) > parse_version(current)


def version_from_filename(path: str) -> str:
    m = SETUP_RE.search(os.path.basename(path))
    return m.group(1) if m else ""


def _get_json(url: str):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=20) as r:
        return json.loads(r.read())


def check(source: str) -> dict | None:
    """Returns {version, url|path, sha256, notes} for the newest available build, or None.

    source can be:  owner/repo (GitHub Releases) · https://…/latest.json · a folder path
    """
    source = (source or "").strip()
    if not source:
        return None
    if os.path.isdir(source):
        manifest = os.path.join(source, "latest.json")
        if os.path.isfile(manifest):
            with open(manifest, encoding="utf-8-sig") as f:
                j = json.load(f)
            p = j.get("path") or j.get("file") or ""
            j["path"] = p if os.path.isabs(p) else os.path.join(source, p)
            return j
        best = None
        for p in glob.glob(os.path.join(source, "CastForge*Setup*.exe")):
            v = version_from_filename(p)
            if v and (best is None or parse_version(v) > parse_version(best["version"])):
                best = {"version": v, "path": p, "notes": ""}
        return best
    if source.lower().startswith(("http://", "https://")):
        j = _get_json(source)
        return {"version": j["version"], "url": j["url"], "sha256": j.get("sha256", ""), "notes": j.get("notes", "")}
    if re.fullmatch(r"[\w.-]+/[\w.-]+", source):
        j = _get_json(f"https://api.github.com/repos/{source}/releases/latest")
        exe = next((a for a in j.get("assets", []) if SETUP_RE.search(a["name"])), None)
        if not exe:
            return None
        sha = ""
        sha_asset = next((a for a in j["assets"] if a["name"] == exe["name"] + ".sha256"), None)
        if sha_asset:
            try:
                with urllib.request.urlopen(urllib.request.Request(sha_asset["browser_download_url"], headers=UA),
                                            timeout=20) as r:
                    sha = r.read().decode().split()[0]
            except Exception:
                sha = ""
        return {"version": j.get("tag_name", "").lstrip("v") or version_from_filename(exe["name"]),
                "url": exe["browser_download_url"], "sha256": sha, "notes": j.get("body", "")}
    raise ValueError("Update source must be a GitHub 'owner/repo', a URL to latest.json, or a folder.")


def download(url: str, dest: str, progress=lambda done, total: None) -> str:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=60) as r, open(dest + ".part", "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            progress(done, total)
    os.replace(dest + ".part", dest)
    return dest


def sha256_of(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify(path: str, expected: str):
    if expected and sha256_of(path).lower() != expected.lower():
        raise ValueError("The downloaded update is damaged (checksum mismatch). Please try again.")


def looks_like_installer(path: str) -> bool:
    try:
        with open(path, "rb") as f:
            return f.read(2) == b"MZ"
    except OSError:
        return False


def installed_for_all_users() -> bool:
    """True when CastForge lives in Program Files (needs administrator rights to update)."""
    if not getattr(sys, "frozen", False):
        return False
    exe = os.path.normcase(os.path.abspath(sys.executable))
    for var in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
        base = os.environ.get(var)
        if base and exe.startswith(os.path.normcase(os.path.abspath(base)) + os.sep):
            return True
    return False


def update_log_path() -> str:
    return os.path.join(os.environ.get("TEMP", os.path.expanduser("~")), "CastForge-update.log")


def launch_installer(path: str):
    """Starts the installer a few seconds after CastForge closes. It shows its progress window and any
    error, asks for administrator permission when CastForge is installed in Program Files, writes a log,
    and starts CastForge again when it's done."""
    if not sys.platform.startswith("win"):
        raise RuntimeError("Installing updates is only possible on Windows.")
    all_users = installed_for_all_users()
    q = lambda x: x.replace("'", "''")
    args = ["/SILENT", "/NORESTART", "/CLOSEAPPLICATIONS", f'/LOG="{update_log_path()}"',
            "/ALLUSERS" if all_users else "/CURRENTUSER"]
    arglist = ",".join(f"'{q(a)}'" for a in args)
    elevate = " -Verb RunAs" if all_users else ""
    ps = (f"Start-Sleep -Seconds 3; "
          f"try {{ Start-Process -FilePath '{q(path)}' -ArgumentList {arglist}{elevate} -ErrorAction Stop }} "
          f"catch {{ Start-Process -FilePath '{q(path)}' }}")   # e.g. permission prompt declined → normal setup
    subprocess.Popen(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
                     close_fds=True, creationflags=0x00000008 | 0x08000000)  # DETACHED | NO_WINDOW
    return all_users
