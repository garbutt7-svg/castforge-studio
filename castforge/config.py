"""Settings, profiles and paths. Secrets (stream keys, YouTube token) are stored
encrypted with Windows DPAPI."""
from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import asdict

from .engine import Settings
from .platform_win import protect, unprotect

APP_NAME = "CastForge Studio"

SECRET_FIELDS = ("yt_token", "twitch_token", "kick_client_secret", "kick_token")

# Settings a profile does NOT carry (account / app level)
PROFILE_EXCLUDE = {"destinations", "yt_client_secret", "yt_token", "schedules", "update_source",
                   "update_auto_check", "hotkeys", "ffmpeg_path", "encoders_chosen", "twitch_channel",
                   "twitch_client_id", "twitch_token", "kick_client_id", "kick_client_secret", "kick_token"}


def config_dir() -> str:
    if sys.platform.startswith("win"):
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    d = os.path.join(base, "CastForge")
    os.makedirs(d, exist_ok=True)
    return d


def runtime_dir() -> str:
    d = os.path.join(config_dir(), "runtime")
    os.makedirs(d, exist_ok=True)
    return d


def profiles_dir() -> str:
    d = os.path.join(config_dir(), "profiles")
    os.makedirs(d, exist_ok=True)
    return d


def config_path() -> str:
    return os.path.join(config_dir(), "config.json")


def resource_path(name: str) -> str:
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(base, name)


def default_rec_folder() -> str:
    vids = os.path.join(os.path.expanduser("~"), "Videos")
    return os.path.join(vids if os.path.isdir(vids) else os.path.expanduser("~"), "CastForge")


def _to_disk(s: Settings) -> dict:
    d = asdict(s)
    for dest in d["destinations"]:
        dest["key_enc"] = protect(dest.pop("key", ""))
    for k in SECRET_FIELDS:
        d[k + "_enc"] = protect(d.pop(k, ""))
    return d


def _from_disk(d: dict) -> Settings:
    for dest in d.get("destinations", []):
        dest["key"] = unprotect(dest.pop("key_enc", "")) or dest.get("key", "")
    for k in SECRET_FIELDS:
        d[k] = unprotect(d.pop(k + "_enc", "")) or d.get(k, "")
    return Settings.from_dict(d)


def load() -> Settings:
    try:
        with open(config_path(), "r", encoding="utf-8") as f:
            s = _from_disk(json.load(f))
    except Exception:
        s = Settings()
    if not s.rec_folder:
        s.rec_folder = default_rec_folder()
    return s


def _write_json(path: str, data: dict):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


def save(s: Settings):
    _write_json(config_path(), _to_disk(s))


# ------------------------------------------------------------------ profiles
def _safe(name: str) -> str:
    return re.sub(r"[^\w\- ]", "_", name).strip() or "Profile"


def list_profiles() -> list:
    return sorted(os.path.splitext(f)[0] for f in os.listdir(profiles_dir()) if f.endswith(".json"))


def save_profile(name: str, s: Settings):
    d = {k: v for k, v in asdict(s).items() if k not in PROFILE_EXCLUDE}
    _write_json(os.path.join(profiles_dir(), _safe(name) + ".json"), d)


def apply_profile(name: str, s: Settings) -> Settings:
    with open(os.path.join(profiles_dir(), _safe(name) + ".json"), encoding="utf-8") as f:
        prof = json.load(f)
    merged = asdict(s)
    merged.update({k: v for k, v in prof.items() if k not in PROFILE_EXCLUDE})
    out = Settings.from_dict(merged)
    out.destinations = s.destinations
    for k in SECRET_FIELDS:
        setattr(out, k, getattr(s, k))
    return out


def delete_profile(name: str):
    p = os.path.join(profiles_dir(), _safe(name) + ".json")
    if os.path.exists(p):
        os.remove(p)
