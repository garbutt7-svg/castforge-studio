"""CastForge engine: builds a single FFmpeg pipeline that captures, composes scenes
and overlays, records (up to 8K, optional vertical Shorts copy and auto-split),
keeps a replay buffer, feeds the multistream relay and a live preview.

Live changes (scene switch, fades, moving overlays, volume) are sent to the
running FFmpeg through its stdin command interface, so nothing restarts.

GUI-free so it can be tested on its own.
"""
from __future__ import annotations

import glob
import io
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field, fields
from typing import Callable, Optional

IS_WIN = sys.platform.startswith("win")
NO_WINDOW = 0x08000000 if IS_WIN else 0  # CREATE_NO_WINDOW

RESOLUTIONS = {
    "8K (7680x4320)": (7680, 4320),
    "5K (5120x2880)": (5120, 2880),
    "4K (3840x2160)": (3840, 2160),
    "1440p (2560x1440)": (2560, 1440),
    "1080p (1920x1080)": (1920, 1080),
    "720p (1280x720)": (1280, 720),
}

PLATFORM_PRESETS = {
    "YouTube": "rtmp://a.rtmp.youtube.com/live2",
    "Twitch": "rtmp://live.twitch.tv/app",
    "Facebook Live": "rtmps://live-api-s.facebook.com:443/rtmp",
    "Kick": "",
    "TikTok": "",
    "X (Twitter)": "",
    "Custom RTMP": "",
}

POSITIONS = {  # preset -> (x_pct, y_pct) of the item's top-left, for an item of size (w_pct, h_pct)
    "top-left": lambda w, h: (2, 2),
    "top-right": lambda w, h: (98 - w, 2),
    "bottom-left": lambda w, h: (2, 98 - h),
    "bottom-right": lambda w, h: (98 - w, 98 - h),
    "center": lambda w, h: ((100 - w) / 2, (100 - h) / 2),
}

RECORD_ENCODERS = ["hevc_nvenc", "av1_nvenc", "hevc_amf", "av1_amf", "hevc_qsv",
                   "av1_qsv", "h264_nvenc", "h264_amf", "h264_qsv",
                   "libsvtav1", "libx265", "libx264"]
STREAM_ENCODERS = ["h264_nvenc", "h264_amf", "h264_qsv", "libx264"]
HW_SUFFIXES = ("_nvenc", "_amf", "_qsv")
VERTICAL_MODES = {"crop": "Centre crop", "blur": "Fit + blurred background", "cam_top": "Webcam on top, game below"}


class BuildError(Exception):
    """Settings can't produce a valid pipeline; message is user-facing."""


# =========================================================================== settings
@dataclass
class Destination:
    name: str = "YouTube"
    platform: str = "YouTube"
    server: str = PLATFORM_PRESETS["YouTube"]
    key: str = ""
    enabled: bool = True
    account: str = ""             # "youtube" / "twitch" / "kick" when the key comes from a connected account

    def url(self) -> str:
        server = self.server.strip().rstrip("/")
        key = self.key.strip()
        return f"{server}/{key}" if key else server


SOURCE_KINDS = {
    "display": "Display capture", "game": "Game capture", "window": "Window capture (GDI)",
    "webcam": "Webcam / capture card", "image": "Image", "video": "Video file (loops)",
    "text": "Text", "clock": "Clock", "color": "Colour block", "test": "Test pattern",
}
LIVE_KINDS = {"display", "game", "window", "webcam", "video", "test", "clock"}   # change every frame
FIT_KINDS = {"display", "game", "window", "image", "video", "test"}
HEAVY_KINDS = {"display", "game", "window", "webcam", "video", "test"}             # keep aspect inside the box


def new_id() -> str:
    return uuid.uuid4().hex[:8]


@dataclass
class Source:
    id: str = ""
    name: str = "Source"
    kind: str = "display"
    visible: bool = True
    x_pct: float = 0.0          # box position/size as % of the canvas
    y_pct: float = 0.0
    w_pct: float = 100.0
    h_pct: float = 100.0
    centered: bool = False      # text: centre on screen
    display_index: int = 0
    display_rect: Optional[list] = None
    capture_method: str = "ddagrab"
    cursor: bool = True
    window_title: str = ""
    window_exe: str = ""
    device: str = ""
    dev_size: str = ""          # capture card / webcam mode: "" = automatic, else e.g. "1920x1080"
    dev_fps: float = 0
    dev_format: str = ""        # "", "vcodec=mjpeg", "pixel_format=nv12", …
    path: str = ""
    text: str = ""
    size_pct: float = 4.0       # text font size as % of canvas height
    color: str = "white"
    box: bool = True

    def __post_init__(self):
        if not self.id:
            self.id = new_id()

    @property
    def full_screen(self) -> bool:
        return self.x_pct <= 0.5 and self.y_pct <= 0.5 and self.w_pct >= 99.5 and self.h_pct >= 99.5


def make_source(kind: str, **kw) -> Source:
    """A new source with sensible defaults for its kind."""
    d = dict(kind=kind, name=SOURCE_KINDS.get(kind, kind))
    if kind == "webcam":
        d.update(x_pct=73, y_pct=68, w_pct=25, h_pct=25)
    elif kind == "image":
        d.update(x_pct=2, y_pct=2, w_pct=12, h_pct=12 * 16 / 9)
    elif kind == "text":
        d.update(text="My Channel", x_pct=2, y_pct=88, size_pct=4)
    elif kind == "clock":
        d.update(x_pct=86, y_pct=2, size_pct=4)
    elif kind == "color":
        d.update(color="#14162a")
    d.update(kw)
    return Source(**d)


@dataclass
class Scene:
    name: str = "Scene"
    sources: list = field(default_factory=list)     # bottom → top
    # pre-2.1 fields, only read to migrate old settings
    kind: str = ""
    image_path: str = ""
    color: str = ""
    text: str = ""


@dataclass
class TextItem:  # pre-2.1 text overlay, kept for migration
    enabled: bool = True
    kind: str = "text"
    text: str = "My Channel"
    x_pct: float = 2.0
    y_pct: float = 2.0
    size_pct: float = 4.0
    color: str = "white"
    box: bool = True
    all_scenes: bool = False


@dataclass
class Schedule:
    name: str = "Evening stream"
    enabled: bool = True
    days: list = field(default_factory=lambda: [0, 1, 2, 3, 4])   # Mon=0
    start: str = "20:00"
    duration_min: int = 120
    action: str = "record"          # record | stream | both
    profile: str = ""


def _title_scene(name, text):
    return Scene(name, [make_source("color", name="Background", color="#14162a"),
                        make_source("text", name="Title", text=text, size_pct=8, box=False, centered=True)])


def default_scenes():
    return [Scene("Gameplay", [make_source("display", name="Screen")]),
            _title_scene("Starting Soon", "Starting soon…"),
            _title_scene("Be Right Back", "Be right back"),
            _title_scene("Ending", "Thanks for watching!")]


def migrate_scenes(s) -> None:
    """Turn pre-2.1 scenes (one global capture + global overlays) into per-scene sources."""
    if not any(sc.kind and not sc.sources for sc in s.scenes):
        return
    texts = [TextItem(**x) if isinstance(x, dict) else x for x in (s.texts or [])]

    def text_src(t):
        return make_source("clock" if t.kind == "clock" else "text", text=t.text, x_pct=t.x_pct, y_pct=t.y_pct,
                           size_pct=t.size_pct, color=t.color, box=t.box, name="Clock" if t.kind == "clock" else "Text")
    for sc in s.scenes:
        if sc.sources or not sc.kind:
            continue
        src = []
        if sc.kind == "capture":
            st = s.source_type
            if st == "game":
                src.append(make_source("game", name="Game", window_title=s.window_title, window_exe=s.window_exe,
                                       cursor=s.capture_cursor))
            elif st == "window":
                src.append(make_source("window", name="Window", window_title=s.window_title, cursor=s.capture_cursor))
            elif st == "test":
                src.append(make_source("test"))
            else:
                src.append(make_source("display", name="Screen", display_index=s.display_index,
                                       display_rect=s.display_rect, capture_method=s.capture_method,
                                       cursor=s.capture_cursor))
            if s.webcam_enabled and s.webcam_device:
                src.append(make_source("webcam", name="Webcam", device=s.webcam_device, x_pct=s.webcam_x_pct,
                                       y_pct=s.webcam_y_pct, w_pct=s.webcam_w_pct, h_pct=s.webcam_w_pct))
            if s.image_enabled and s.image_path:
                src.append(make_source("image", name="Logo", path=s.image_path, x_pct=s.image_x_pct,
                                       y_pct=s.image_y_pct, w_pct=s.image_w_pct,
                                       h_pct=s.image_w_pct * (s.image_aspect or 1) * 16 / 9))
            src += [text_src(t) for t in texts if t.enabled and not t.all_scenes]
        else:
            if sc.kind == "image" and sc.image_path:
                src.append(make_source("image", name="Background", path=sc.image_path, x_pct=0, y_pct=0,
                                       w_pct=100, h_pct=100))
            else:
                src.append(make_source("color", name="Background", color=sc.color or "#14162a"))
            if sc.text:
                src.append(make_source("text", name="Title", text=sc.text, size_pct=8, box=False, centered=True))
        src += [text_src(t) for t in texts if t.enabled and t.all_scenes]
        sc.sources, sc.kind = src, ""


DEFAULT_UPDATE_SOURCE = "garbutt7-svg/castforge-studio"

DEFAULT_HOTKEYS = {
    "record": "ctrl+alt+r", "stream": "ctrl+alt+s", "replay_buffer": "ctrl+alt+b",
    "save_replay": "ctrl+alt+c", "scene_next": "ctrl+alt+right", "scene_prev": "ctrl+alt+left",
    "mute_mic": "ctrl+alt+m",
}


@dataclass
class Settings:
    ffmpeg_path: str = ""
    # capture
    source_type: str = "display"          # display | window | game | test
    display_index: int = 0
    display_rect: Optional[list] = None   # [x, y, w, h] for GDI capture
    window_title: str = ""
    window_exe: str = ""
    capture_method: str = "ddagrab"       # ddagrab | gdigrab
    capture_cursor: bool = True
    # scenes
    scenes: list = field(default_factory=default_scenes)
    active_scene: int = 0
    transition: str = "fade"              # cut | fade
    # overlays (positions/sizes in % of the canvas)
    webcam_enabled: bool = False
    webcam_device: str = ""
    webcam_x_pct: float = 73.0
    webcam_y_pct: float = 68.0
    webcam_w_pct: float = 25.0
    image_enabled: bool = False
    image_path: str = ""
    image_x_pct: float = 2.0
    image_y_pct: float = 2.0
    image_w_pct: float = 12.0
    image_aspect: float = 1.0             # h/w, filled in by the GUI
    texts: list = field(default_factory=list)
    # audio
    mic_enabled: bool = False
    mic_device: str = ""
    mic_volume: int = 100
    mic_muted: bool = False
    mic_denoise: bool = True
    mic_denoise_strength: int = 25        # afftdn noise floor (dB)
    mic_gate: bool = False
    mic_gate_db: int = -45
    desktop_enabled: bool = False
    desktop_device: str = ""
    desktop_volume: int = 100
    desktop_muted: bool = False
    mic_sync_ms: int = 0                  # + delays that audio, − makes it earlier
    desktop_sync_ms: int = 0
    # recording
    rec_resolution: str = "8K (7680x4320)"
    rec_fps: int = 60
    rec_encoder: str = "hevc_nvenc"
    rec_bitrate_mbps: int = 150
    rec_format: str = "mkv"
    rec_folder: str = ""
    rec_audio_kbps: int = 320
    rec_split_minutes: int = 0
    # vertical / Shorts
    vertical_enabled: bool = False
    vertical_mode: str = "blur"
    vertical_crop_x_pct: int = 50
    vertical_encoder: str = "h264_nvenc"
    vertical_bitrate_kbps: int = 12000
    vertical_clips: bool = True           # also make a vertical copy of saved replays
    # streaming
    stream_resolution: str = "1080p (1920x1080)"
    stream_fps: int = 60
    stream_encoder: str = "h264_nvenc"
    stream_bitrate_kbps: int = 6000
    stream_audio_kbps: int = 160
    destinations: list = field(default_factory=list)
    # replay buffer
    replay_seconds: int = 60
    replay_resolution: str = "1080p (1920x1080)"
    replay_fps: int = 60
    replay_encoder: str = "h264_nvenc"
    replay_bitrate_kbps: int = 15000
    # app
    preview_fps: int = 10
    preview_width: int = 960
    encoders_chosen: bool = False
    hotkeys: dict = field(default_factory=lambda: dict(DEFAULT_HOTKEYS))
    minimize_to_tray: bool = True
    disk_warn_minutes: int = 15
    # chat / YouTube
    twitch_channel: str = ""
    twitch_client_id: str = ""
    twitch_token: str = ""                # refresh token (encrypted on disk)
    kick_client_id: str = ""
    kick_client_secret: str = ""          # encrypted on disk
    kick_token: str = ""                  # refresh token (encrypted on disk)
    yt_client_secret: str = ""
    yt_token: str = ""                    # refresh token (encrypted on disk)
    yt_upload_main: bool = False
    yt_upload_vertical: bool = False
    yt_upload_clips: bool = False
    yt_privacy: str = "private"
    yt_title_main: str = "Gameplay – {date} {time}"
    yt_title_short: str = "Clip {date} {time} #Shorts"
    yt_description: str = "Recorded with CastForge Studio"
    yt_tags: str = "gaming"
    # schedules / updates
    schedules: list = field(default_factory=list)
    update_source: str = DEFAULT_UPDATE_SOURCE
    update_auto_check: bool = True
    pending_update: str = ""              # version being installed, checked at the next start
    pending_update_file: str = ""
    # auto-fix
    compose_full_res: bool = False        # build scenes at full 8K/5K (needs a very fast CPU)
    gpu_upscale: bool = True              # NVIDIA: upscale the recording to 8K on the GPU
    autofix_enabled: bool = True
    autofix_quality: bool = True          # lower fps/resolution when the PC can't keep up
    autofix_bitrate: bool = True          # lower stream bitrate when the upload can't keep up
    ff_drop_options: list = field(default_factory=list)   # input options this FFmpeg rejects
    last_upload_mbps: float = 0.0

    @classmethod
    def from_dict(cls, d: dict) -> "Settings":
        names = {f.name for f in fields(cls)}
        nested = {"destinations": Destination, "scenes": Scene, "texts": TextItem, "schedules": Schedule}
        s = cls(**{k: v for k, v in d.items() if k in names and k not in nested})
        for key, klass in nested.items():
            if key in d:
                kn = {f.name for f in fields(klass)}
                setattr(s, key, [klass(**{k: v for k, v in x.items() if k in kn}) for x in d[key]])
        srcn = {f.name for f in fields(Source)}
        for sc in s.scenes:
            sc.sources = [x if isinstance(x, Source) else Source(**{k: v for k, v in x.items() if k in srcn})
                          for x in (sc.sources or [])]
        if not s.scenes:
            s.scenes = default_scenes()
        migrate_scenes(s)
        if not s.update_source:
            s.update_source = DEFAULT_UPDATE_SOURCE
        hk = dict(DEFAULT_HOTKEYS)
        hk.update(s.hotkeys or {})
        s.hotkeys = hk
        s.active_scene = max(0, min(s.active_scene, len(s.scenes) - 1))
        return s


# =========================================================================== ffmpeg discovery
def find_ffmpeg(preferred: str = "") -> Optional[str]:
    cands = []
    if preferred:
        cands.append(preferred)
    exe = "ffmpeg.exe" if IS_WIN else "ffmpeg"
    base = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
    cands += [os.path.join(base, exe), os.path.join(base, "ffmpeg", "bin", exe),
              os.path.join(os.path.dirname(base), "ffmpeg", "bin", exe)]
    w = shutil.which("ffmpeg")
    if w:
        cands.append(w)
    if IS_WIN:
        la = os.environ.get("LOCALAPPDATA", "")
        cands += sorted(glob.glob(os.path.join(la, "Microsoft", "WinGet", "Packages",
                                               "Gyan.FFmpeg*", "**", "bin", "ffmpeg.exe"),
                                  recursive=True), reverse=True)
        cands += [r"C:\ffmpeg\bin\ffmpeg.exe", r"C:\Program Files\ffmpeg\bin\ffmpeg.exe"]
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return None


def _run(cmd, timeout=30) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, errors="replace",
                          timeout=timeout, creationflags=NO_WINDOW, stdin=subprocess.DEVNULL)


def ffmpeg_version(ff: str) -> str:
    try:
        return _run([ff, "-hide_banner", "-version"]).stdout.splitlines()[0].replace("ffmpeg version ", "")
    except Exception:
        return "unknown"


def available_encoders(ff: str) -> set:
    out = _run([ff, "-hide_banner", "-encoders"]).stdout
    return {m.group(1) for m in re.finditer(r"^\s*V\S*\s+(\S+)", out, re.M)}


def available_filters(ff: str) -> set:
    out = _run([ff, "-hide_banner", "-filters"]).stdout
    return {m.group(1) for m in re.finditer(r"^\s*\S{2,3}\s+(\S+)\s+\S+->", out, re.M)}


def probe_encoder(ff: str, enc: str, w: int, h: int) -> bool:
    """Actually encode a few frames, so we know the GPU/driver really supports it."""
    pix = "nv12" if enc.endswith(HW_SUFFIXES) else "yuv420p"
    cmd = [ff, "-hide_banner", "-loglevel", "error", "-f", "lavfi",
           "-i", f"color=c=black:s={w}x{h}:r=30", "-frames:v", "3", "-pix_fmt", pix, "-c:v", enc]
    if enc == "libsvtav1":
        cmd += ["-preset", "12"]
    elif enc in ("libx264", "libx265"):
        cmd += ["-preset", "ultrafast"]
    cmd += ["-f", "null", "-"]
    try:
        return _run(cmd, timeout=60).returncode == 0
    except Exception:
        return False


def probe_all_encoders(ff: str, progress: Callable[[str], None] = lambda m: None) -> dict:
    have = available_encoders(ff)
    result = {}
    for enc in dict.fromkeys(RECORD_ENCODERS + STREAM_ENCODERS):
        if enc not in have:
            continue
        progress(f"Testing {enc}…")
        ok = probe_encoder(ff, enc, 1920, 1080)
        k8 = False
        if ok and not enc.startswith(("h264", "libx264")):
            k8 = probe_encoder(ff, enc, 7680, 4320) if enc not in ("libx265", "libsvtav1") else True
        result[enc] = {"ok": ok, "8k": k8}
    return result


def list_dshow_devices(ff: str):
    """DirectShow devices on Windows -> (video_names, audio_names)."""
    if not IS_WIN:
        return [], []
    try:
        err = _run([ff, "-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"]).stderr
    except Exception:
        return [], []
    video, audio, section = [], [], None
    for line in err.splitlines():
        if "DirectShow video devices" in line:
            section = "video"; continue
        if "DirectShow audio devices" in line:
            section = "audio"; continue
        if "Alternative name" in line:
            continue
        m = re.search(r'\]\s+"([^"]+)"(?:\s*\(([^)]+)\))?', line)
        if not m:
            continue
        name, kind = m.group(1), (m.group(2) or section or "")
        if "video" in kind and name not in video:
            video.append(name)
        elif "audio" in kind and name not in audio:
            audio.append(name)
    return video, audio


FOURCC = {"0x3231564e": "nv12", "0x30313050": "p010le", "0x32595559": "yuyv422", "0x47504a4d": "mjpeg"}
MODE_RE = re.compile(r"(?:(vcodec|pixel_format)=(\S+)|unknown compression type (0x[0-9A-Fa-f]+))\s+"
                     r"min s=(\d+x\d+) fps=([\d.]+)\s+max s=(\d+x\d+) fps=([\d.]+)")


def parse_dshow_modes(text: str) -> list:
    """[(format_option, "WxH", max_fps), …] best first, from `-list_options true` output."""
    modes = set()
    for m in MODE_RE.finditer(text):
        kind, val, fourcc, _smin, fmin, smax, fmax = m.groups()
        if fourcc:
            name = FOURCC.get(fourcc.lower())
            if not name:
                continue
            fmt = ("vcodec=" if name == "mjpeg" else "pixel_format=") + name
        else:
            fmt = f"{kind}={val}"
        modes.add((fmt, smax, float(fmax)))
        if _smin != smax:
            modes.add((fmt, _smin, float(fmin)))
    area = lambda s: int(s.split("x")[0]) * int(s.split("x")[1])
    return sorted(modes, key=lambda x: (area(x[1]), x[2], x[0].endswith("mjpeg")), reverse=True)


def best_mode(modes: list, W: int, H: int, fps: int):
    """Lightest mode that still covers the canvas: smallest size >= canvas at >= the frame rate,
    uncompressed preferred (decoding 4K MJPEG on the CPU is slow)."""
    area = lambda s: int(s.split("x")[0]) * int(s.split("x")[1])
    need = min(fps, 60) - 0.5
    fast = [m for m in modes if m[2] >= need] or modes
    big_enough = [m for m in fast if area(m[1]) >= W * H]
    pool = big_enough or fast
    best_area = min(area(m[1]) for m in pool) if big_enough else max(area(m[1]) for m in pool)
    same = [m for m in pool if area(m[1]) == best_area]
    raw = [m for m in same if not m[0].endswith("mjpeg")]
    return sorted(raw or same, key=lambda m: (m[2] < fps, m[2]))[0]


def list_dshow_modes(ff: str, device: str) -> list:
    if not IS_WIN or not device:
        return []
    try:
        err = _run([ff, "-hide_banner", "-list_options", "true", "-f", "dshow", "-i", f"video={device}"], timeout=20).stderr
    except Exception:
        return []
    return parse_dshow_modes(err)


def mode_label(fmt: str, size: str, fps: float) -> str:
    return f"{size} @ {fps:g} fps  ({fmt.split('=', 1)[-1]})"


def default_font() -> str:
    cands = [r"C:\Windows\Fonts\segoeuib.ttf", r"C:\Windows\Fonts\arialbd.ttf", r"C:\Windows\Fonts\arial.ttf",
             "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/System/Library/Fonts/Helvetica.ttc"]
    return next((c for c in cands if os.path.isfile(c)), "")


# =========================================================================== helpers
def esc(value) -> str:
    """Escape a value for use as a filter option inside -filter_complex (2 levels)."""
    lvl2 = str(value).replace("\\", "\\\\").replace("'", "\\'").replace(":", "\\:")
    return "'" + lvl2.replace("'", "'\\''") + "'"


def _even(x: float) -> int:
    return max(2, int(round(x)) // 2 * 2)


def _pixfmt(enc: str) -> str:
    return "nv12" if enc.endswith(HW_SUFFIXES) else "yuv420p"


def _color(c: str) -> str:
    c = (c or "black").strip()
    return "0x" + c[1:] if c.startswith("#") else c


def _video_encoder_args(enc: str, kbps: int, fps: int, live: bool, kf_secs: Optional[float] = None) -> list:
    b = f"{kbps}k"
    gop = str(max(1, int(fps * 2)))
    if live:
        maxrate, buf = b, f"{kbps * 2}k"
    else:
        maxrate, buf = f"{int(kbps * 1.5)}k", f"{kbps * 2}k"
    a = ["-c:v", enc]
    if enc.endswith("_nvenc"):
        a += ["-preset", "p5" if live else "p4", "-rc", "cbr" if live else "vbr"]
    elif enc.endswith("_amf"):
        a += ["-quality", "balanced", "-rc", "cbr" if live else "vbr_peak"]
    elif enc.endswith("_qsv"):
        a += ["-preset", "veryfast" if live else "medium"]
    elif enc == "libx264":
        a += ["-preset", "veryfast"]
    elif enc == "libx265":
        a += ["-preset", "ultrafast"]
    elif enc == "libsvtav1":
        a += ["-preset", "10"]
    a += ["-b:v", b, "-maxrate", maxrate, "-bufsize", buf, "-g", gop]
    if enc.startswith("h264") or enc == "libx264":
        a += ["-profile:v", "high"]
    if kf_secs:
        a += ["-force_key_frames", f"expr:gte(t,n_forced*{kf_secs})"]
    return a


def is_h264(enc: str) -> bool:
    return enc.startswith("h264") or enc == "libx264"


def _sync_filter(ms) -> str:
    """Audio sync offset: positive delays the sound, negative makes it earlier."""
    ms = int(ms or 0)
    if ms > 0:
        return f"adelay={ms}:all=1,"
    if ms < 0:
        return f"atrim=start={-ms / 1000:.3f},asetpts=PTS-STARTPTS,"
    return ""


def vertical_graph(mode: str, src: str, out: str, crop_x_pct: int = 50, cam: Optional[str] = None,
                   tag: str = "v") -> list:
    """Filter chains turning a 16:9 label into a 1080x1920 vertical label."""
    p = max(0, min(100, crop_x_pct)) / 100
    if mode == "cam_top" and cam:
        return [f"[{src}]crop=w='min(iw,ih*27/32)':h=ih:x='(iw-ow)*{p}':y=0,scale=1080:1280[{tag}g]",
                f"[{cam}]scale=1080:640:force_original_aspect_ratio=increase,crop=1080:640,setsar=1[{tag}c]",
                f"[{tag}c][{tag}g]vstack=inputs=2,setsar=1[{out}]"]
    if mode == "blur":
        return [f"[{src}]split=2[{tag}a][{tag}b]",
                f"[{tag}a]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,boxblur=12:2,"
                f"scale=1080:1920[{tag}bg]",
                f"[{tag}b]scale=1080:-2[{tag}fg]",
                f"[{tag}bg][{tag}fg]overlay=x=(W-w)/2:y=(H-h)/2,setsar=1[{out}]"]
    return [f"[{src}]crop=w='min(iw,ih*9/16)':h=ih:x='(iw-ow)*{p}':y=0,scale=1080:1920,setsar=1[{out}]"]


def text_layer_size(item: TextItem, text: str, W: int, H: int):
    fs = max(8, int(H * item.size_pct / 100))
    chars = 8 if item.kind == "clock" else max(4, len(text))
    pad = max(4, fs // 4)
    tw = _even(min(W, chars * fs * 0.62 + pad * 3))
    th = _even(fs * 1.35 + pad * 2)
    return fs, pad, tw, th


def canvas_for(s: Settings, outputs: set):
    if "record" in outputs:
        w, h = RESOLUTIONS.get(s.rec_resolution, (3840, 2160))
        if w > 3840 and not s.compose_full_res:   # build scenes at 4K, upscale only the recording
            w, h = 3840, 2160
        return w, h, int(s.rec_fps)
    if "stream" in outputs:
        w, h = RESOLUTIONS.get(s.stream_resolution, (1920, 1080)); return w, h, int(s.stream_fps)
    if "replay" in outputs:
        w, h = RESOLUTIONS.get(s.replay_resolution, (1920, 1080)); return w, h, int(s.replay_fps)
    return 1280, 720, 30


def validate(s: Settings, outputs: set):
    if "record" in outputs:
        w, _ = RESOLUTIONS.get(s.rec_resolution, (0, 0))
        if w > 4096 and is_h264(s.rec_encoder):
            raise BuildError("H.264 can't encode wider than 4096 px.\n"
                             "For 5K/8K pick an HEVC or AV1 encoder in Settings → Recording.")
        if not s.rec_folder:
            raise BuildError("Choose a recordings folder in Settings → Recording.")
    if "stream" in outputs and not is_h264(s.stream_encoder):
        raise BuildError("Streaming needs an H.264 encoder (RTMP platforms expect H.264).")
    for sc in s.scenes:
        for src in sc.sources:
            where = f"Scene “{sc.name}”, source “{src.name}”"
            if src.kind == "window" and not src.window_title:
                raise BuildError(f"{where}: pick a window to capture.")
            if src.kind == "game" and not (src.window_exe or src.window_title):
                raise BuildError(f"{where}: pick the game to capture.")
            if src.kind == "webcam" and not src.device:
                raise BuildError(f"{where}: pick a webcam / capture device.")
            if src.kind in ("image", "video") and not os.path.isfile(src.path):
                raise BuildError(f"{where}: file not found.")


def overlay_pos(src: "Source", W: int, H: int, bw: int, bh: int):
    """FFmpeg x/y expressions for a source layer (also used for live moves)."""
    if not src.visible:
        return str(W + 16), "0"                       # parked off-canvas → can be shown again live
    if src.centered:
        return "(main_w-overlay_w)/2", "(main_h-overlay_h)/2"
    x, y = _even(W * src.x_pct / 100), _even(H * src.y_pct / 100)
    if src.kind in FIT_KINDS:                          # centre the fitted picture inside its box
        return f"{x}+({bw}-overlay_w)/2", f"{y}+({bh}-overlay_h)/2"
    return str(x), str(y)


# =========================================================================== builder
class Build:
    """Result of build_command: the argv plus what the GUI needs to control it."""

    def __init__(self):
        self.cmd: list = []
        self.canvas = (1920, 1080, 30)
        self.outputs: set = set()
        self.scene_names: list = []
        self.has_select = False
        self.has_fade = False
        self.text_files: dict = {}      # index -> path
        self.audio_srcs: list = []      # "mic", "desktop"
        self.files: list = []           # complete when the session ends (non-split)
        self.seg_lists: list = []       # split recordings: list files of finished parts
        self.overlays: dict = {}        # (scene_idx, source_id) -> (box_w_px, box_h_px)
        self.live_scenes: set = set()
        self.chosen_modes: dict = {}    # capture device -> mode picked automatically
        self.paired_audio: dict = {}    # audio device -> capture device it was opened with   # scenes re-composed every frame (sources can move live)


def build_command(s: Settings, outputs: set, *, ffmpeg: Optional[str] = None, runtime_dir: str = "",
                  rec_base: Optional[str] = None, relay_port: Optional[int] = None,
                  ts_offset: float = 0.0, replay_dir: Optional[str] = None,
                  text_values: Optional[dict] = None, filters: Optional[set] = None,
                  skip_sources: Optional[set] = None, mute_audio: Optional[set] = None,
                  device_modes: Optional[dict] = None) -> Build:
    outputs = set(outputs)
    if not outputs:
        raise BuildError("Nothing to do.")
    skip_sources, mute_audio = set(skip_sources or ()), set(mute_audio or ())
    if skip_sources:
        import copy as _copy
        s = _copy.deepcopy(s)
        for sc in s.scenes:
            sc.sources = [x for x in sc.sources if x.id not in skip_sources]
    validate(s, outputs)
    ff = ffmpeg or find_ffmpeg(s.ffmpeg_path)
    if not ff:
        raise BuildError("FFmpeg wasn't found. Run install_ffmpeg.bat or set its path in Settings → General.")
    if "stream" in outputs and not relay_port:
        raise BuildError("Internal: stream relay isn't running.")
    runtime_dir = runtime_dir or os.path.join(os.path.expanduser("~"), ".castforge_runtime")
    os.makedirs(runtime_dir, exist_ok=True)
    text_values = text_values or {}
    b = Build()
    W, H, fps = canvas_for(s, outputs)
    b.canvas, b.outputs = (W, H, fps), outputs
    vertical = "record" in outputs and s.vertical_enabled
    font = default_font()

    args = [ff, "-hide_banner", "-loglevel", "warning", "-stats", "-stats_period", "1", "-y",
            "-filter_complex_threads", str(max(2, min(16, os.cpu_count() or 4)))]
    gpu_dev = False
    fc: list = []
    n_in = 0

    def add_input(a):
        nonlocal n_in
        args.extend(a)
        n_in += 1
        return n_in - 1

    tq = []  # FFmpeg 8 no longer accepts -thread_queue_size on inputs (it is a muxer option now)
    no_dda = filters is not None and "ddagrab" not in filters
    full_fit = (f"scale={W}:{H}:force_original_aspect_ratio=decrease:flags=bicubic,"
                f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,format=yuv420p")
    loop = f"loop=loop=-1:size=1,setpts=N/({fps}*TB)"

    # ---- shared inputs: each capture device/file is opened once and split to every scene using it
    def input_key(src):
        k = src.kind
        if k == "display":
            method = "gdigrab" if (src.capture_method == "gdigrab" or no_dda) else "ddagrab"
            return ("display", method, int(src.display_index), tuple(src.display_rect or ()), bool(src.cursor))
        if k == "game":
            return ("game", src.window_exe, src.window_title, bool(src.cursor))
        if k == "window":
            return ("window", src.window_title, bool(src.cursor))
        if k == "webcam":
            return ("webcam", src.device, src.dev_size, float(src.dev_fps or 0), src.dev_format)
        if k in ("image", "video"):
            return (k, os.path.abspath(src.path))
        if k == "test":
            return ("test",)
        return None

    takes: dict = {}

    def take(key):
        lst = takes.setdefault(key, [])
        lab = f"in{list(takes).index(key)}_{len(lst)}"
        lst.append(lab)
        return lab

    def raw_chain(key):
        kind = key[0]
        if kind == "display":
            _, method, idx, rect, cur = key
            c = "1" if cur else "0"
            if method == "ddagrab":
                return f"ddagrab=output_idx={idx}:framerate={fps}:draw_mouse={c},hwdownload,format=bgra,setpts=PTS-STARTPTS"
            a = ["-f", "gdigrab", *tq, "-framerate", str(fps), "-draw_mouse", c]
            if rect:
                x, y, w, h = rect
                a += ["-offset_x", str(x), "-offset_y", str(y), "-video_size", f"{w}x{h}"]
            return f"[{add_input(a + ['-i', 'desktop'])}:v]fps={fps},setpts=PTS-STARTPTS"
        if kind == "game":
            if filters is not None and "gfxcapture" not in filters:
                raise BuildError("Game capture needs FFmpeg 8.1 or newer (gfxcapture).\n"
                                 "Reinstall CastForge (it bundles FFmpeg) or use Window/Display capture.")
            _, exe, title, cur = key
            target = (f"window_exe={esc('(?i)^' + re.escape(exe) + '$')}" if exe
                      else f"window_title={esc('(?i)' + re.escape(title))}")
            return (f"gfxcapture={target}:max_framerate={fps}:capture_cursor={1 if cur else 0},hwdownload,"
                    f"format=bgra,fps={fps},setpts=PTS-STARTPTS")
        if kind == "window":
            i = add_input(["-f", "gdigrab", *tq, "-framerate", str(fps), "-draw_mouse", "1" if key[2] else "0",
                           "-i", f"title={key[1]}"])
            return f"[{i}:v]fps={fps},setpts=PTS-STARTPTS"
        if kind == "webcam":
            if key[1].startswith("lavfi:"):  # test-suite
                i = add_input(["-re", "-f", "lavfi", "-i", key[1][6:]])
            else:
                _, dev, size, dfps, fmt = key
                if not size and (device_modes or {}).get(dev):     # Automatic → best match for this canvas
                    fmt, size, dfps = best_mode(device_modes[dev], W, H, fps)
                    b.chosen_modes[dev] = mode_label(fmt, size, dfps)
                a = ["-f", "dshow", "-rtbufsize", "1024M"]
                if size:
                    a += ["-video_size", size]
                if dfps:
                    a += ["-framerate", f"{dfps:g}"]
                if fmt.startswith("vcodec="):
                    a += ["-vcodec", fmt[7:]]
                elif fmt.startswith("pixel_format="):
                    a += ["-pixel_format", fmt[13:]]
                aud = pair_audio.get(dev)
                if aud:
                    i = add_input(a + ["-audio_buffer_size", "50", "-i", f"video={dev}:audio={aud}"])
                    paired_inputs[aud] = i
                    b.paired_audio[aud] = dev
                else:
                    i = add_input(a + ["-i", f"video={dev}"])
            # no setpts here: FFmpeg already starts each input at zero, and re-zeroing only the picture
            # would pull it away from the sound recorded alongside it
            return f"[{i}:v]fps={fps}"
        if kind == "video":
            i = add_input(["-stream_loop", "-1", "-re", "-i", key[1]])
            return f"[{i}:v]fps={fps},setpts=PTS-STARTPTS"
        if kind == "image":
            return f"[{add_input(['-i', key[1]])}:v]null"
        return f"[{add_input(['-re', '-f', 'lavfi', '-i', f'testsrc2=size=1920x1080:rate={fps}'])}:v]setpts=PTS-STARTPTS"

    def layer(src, k, n):
        """Chain for one source scaled to its box → label (RGBA where it matters)."""
        bw, bh = _even(W * src.w_pct / 100), _even(H * src.h_pct / 100)
        lab = f"L{k}_{n}"
        kind = src.kind
        if kind in ("text", "clock"):
            path = os.path.join(runtime_dir, f"text_{src.id}.txt")
            b.text_files[src.id] = path
            value = text_values.get(src.id, time.strftime("%H:%M:%S") if kind == "clock" else src.text)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(value)
            fs, pad, tw, th = text_layer_size(src, value, W, H)
            style = (f":box=1:boxcolor=black@0.55:boxborderw={pad}" if src.box
                     else f":borderw={max(2, fs // 18)}:bordercolor=black@0.7")
            fc.append(f"color=c=black@0:s={tw}x{th}:r={fps},format=rgba,"
                      f"drawtext=fontfile={esc(font)}:textfile={esc(path)}:reload=1:fontsize={fs}"
                      f":fontcolor={esc(_color(src.color))}:x={pad}:y={pad}{style}[{lab}]")
            return lab, tw, th
        if kind == "color":
            fc.append(f"color=c={esc(_color(src.color))}:s={bw}x{bh}:r={fps},format=rgba,{loop}[{lab}]")
            return lab, bw, bh
        inp = take(input_key(src))
        if kind == "webcam":
            fc.append(f"[{inp}]scale={bw}:{bh}:force_original_aspect_ratio=increase,crop={bw}:{bh},setsar=1[{lab}]")
        elif kind == "image":
            fc.append(f"[{inp}]scale={bw}:{bh}:force_original_aspect_ratio=decrease,setsar=1,format=rgba,{loop}[{lab}]")
        else:
            fc.append(f"[{inp}]scale={bw}:{bh}:force_original_aspect_ratio=decrease:flags=bicubic,setsar=1[{lab}]")
        return lab, bw, bh

    # ---- scenes
    scenes = s.scenes or default_scenes()
    b.scene_names = [sc.name for sc in scenes]
    labels = []
    for k, sc in enumerate(scenes):
        srcs = [x for x in sc.sources if x.kind in SOURCE_KINDS]
        # hidden capture/webcam/video sources are not captured at all (they cost CPU every frame);
        # hidden text/images/colours stay parked off-screen so they can be shown instantly
        srcs = [x for x in srcs if x.visible or x.kind not in HEAVY_KINDS]
        live = any(x.kind in LIVE_KINDS for x in srcs)
        if not live:
            srcs = [x for x in srcs if x.visible]        # frozen scene: hidden sources simply left out
        vis = [x for x in srcs if x.visible]
        first = vis[0] if vis else None
        rest = list(srcs)
        if first is not None and first.full_screen and first.kind in FIT_KINDS | {"color", "webcam"}:
            rest.remove(first)                           # use it as the background directly (cheaper)
            if first.kind == "color":
                fc.append(f"color=c={esc(_color(first.color))}:s={W}x{H}:r={fps},format=yuv420p,{loop}[B{k}_0]")
            elif first.kind == "webcam":                 # capture card filling the screen: crop-to-fill, no overlay
                inp = take(input_key(first))
                fc.append(f"[{inp}]scale={W}:{H}:force_original_aspect_ratio=increase:flags=bicubic,crop={W}:{H},"
                          f"setsar=1,format=yuv420p[B{k}_0]")
            else:
                inp = take(input_key(first))
                fc.append(f"[{inp}]{full_fit}{',' + loop if first.kind == 'image' else ''}[B{k}_0]")
        else:
            fc.append(f"color=c=black:s={W}x{H}:r={fps},format=yuv420p,{loop}[B{k}_0]")
        cur = f"B{k}_0"
        for n, src in enumerate(rest, start=1):
            lab, bw, bh = layer(src, k, n)
            x, y = overlay_pos(src, W, H, bw, bh)
            fc.append(f"[{cur}][{lab}]overlay@o{k}_{src.id}=x={esc(x)}:y={esc(y)}:eof_action=repeat:format=auto[B{k}_{n}]")
            b.overlays[(k, src.id)] = (bw, bh)
            cur = f"B{k}_{n}"
        tail = "format=yuv420p" + ("" if live else "," + loop)
        fc.append(f"[{cur}]{tail}[sc{k}]")
        if live:
            b.live_scenes.add(k)
        labels.append(f"[sc{k}]")
    active = max(0, min(s.active_scene, len(scenes) - 1))
    if len(scenes) > 1:
        fc.append("".join(labels) + f"streamselect@scn=inputs={len(scenes)}:map={active}[sel]")
        b.has_select = True
    else:
        fc.append("[sc0]null[sel]")
    if s.transition == "fade" and len(scenes) > 1:
        fc.append("[sel]eq@fade[comp]")
        b.has_fade = True
    else:
        fc.append("[sel]null[comp]")

    # ---- vertical "webcam on top" needs the raw game/screen and the raw webcam
    all_srcs = [x for sc in scenes for x in sc.sources]
    cap = next((x for x in all_srcs if x.kind in ("game", "display", "window", "test", "video")), None)
    cam = next((x for x in all_srcs if x.kind == "webcam"), None)
    cam_top = vertical and s.vertical_mode == "cam_top" and cap is not None and cam is not None
    vbase = take(input_key(cap)) if cam_top else None
    vcam = take(input_key(cam)) if cam_top else None

    # ---- a capture card's own sound is opened together with its picture (one device, one clock)
    pair_audio, paired_inputs = {}, {}
    wanted_audio = [d for on, d, role in ((s.mic_enabled, s.mic_device, "mic"), (s.desktop_enabled, s.desktop_device, "desktop"))
                    if on and d and role not in mute_audio and not d.startswith("lavfi:")]
    for key in takes:
        if key[0] == "webcam" and not key[1].startswith("lavfi:"):
            dev = key[1]
            match = next((a for a in wanted_audio if dev.lower() in a.lower() and a not in pair_audio.values()), None)
            if match:
                pair_audio[dev] = match

    # ---- emit each shared input once, split to all its users
    for key, labs in takes.items():
        raw = raw_chain(key)
        if len(labs) == 1:
            fc.append(f"{raw}[{labs[0]}]")
        else:
            fc.append(f"{raw},split={len(labs)}" + "".join(f"[{l}]" for l in labs))

    # ---------------------------------------------------------------- audio
    a_outs = [o for o in ("record", "stream", "replay") if o in outputs]
    if vertical:
        a_outs.append("vertical")
    srcs = []

    def audio_input(dev):
        if dev in paired_inputs:      # already open together with its capture card picture
            return paired_inputs[dev]
        if dev.startswith("lavfi:"):  # used by the test-suite
            return add_input(["-f", "lavfi", "-i", dev[6:]])
        return add_input(["-f", "dshow", *tq, "-audio_buffer_size", "50", "-i", f"audio={dev}"])

    if s.mic_enabled and s.mic_device and "mic" not in mute_audio:
        filt = ""
        if s.mic_denoise:
            filt += f"afftdn=nf=-{max(20, min(80, s.mic_denoise_strength))}:tn=1,"
        if s.mic_gate:
            thr = 10 ** (max(-80, min(0, s.mic_gate_db)) / 20)
            filt += f"agate=threshold={thr:.5f}:attack=5:release=150,"
        srcs.append(("mic", audio_input(s.mic_device), 0 if s.mic_muted else s.mic_volume,
                     _sync_filter(s.mic_sync_ms) + filt))
    if s.desktop_enabled and s.desktop_device and "desktop" not in mute_audio:
        srcs.append(("desktop", audio_input(s.desktop_device), 0 if s.desktop_muted else s.desktop_volume,
                     _sync_filter(s.desktop_sync_ms)))
    if srcs and not a_outs and "preview" in outputs:
        a_outs = ["meter"]
    if a_outs:
        if not srcs:  # platforms reject streams without audio
            srcs.append(("silence", add_input(["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]), 100, ""))
        alabels = []
        for k, (name, i, vol, filt) in enumerate(srcs):
            meter = ""
            if name != "silence":
                meter = (",asetnsamples=n=2400:p=0,astats=metadata=1:reset=1:measure_perchannel=none"
                         ":measure_overall=Peak_level+RMS_level"
                         f",ametadata=mode=add:key=cfsrc:value={name},ametadata=mode=print:direct=1:file={esc('pipe:2')}")
                b.audio_srcs.append(name)
            fc.append(f"[{i}:a]aresample=48000:async=1,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                      f"{filt}volume@v_{name}={max(0, vol) / 100:.2f}{meter}[a{k}]")
            alabels.append(f"[a{k}]")
        mix = (f"{''.join(alabels)}amix=inputs={len(alabels)}:normalize=0:dropout_transition=0"
               if len(alabels) > 1 else f"{alabels[0]}anull")
        if len(a_outs) > 1:
            fc.append(f"{mix},asplit={len(a_outs)}" + "".join(f"[a_{o}]" for o in a_outs))
        else:
            fc.append(f"{mix}[a_{a_outs[0]}]")

    # ---------------------------------------------------------------- video branches
    v_outs = [o for o in ("record", "stream", "replay", "preview") if o in outputs]
    if vertical and not cam_top:
        v_outs.append("vertical")
    if len(v_outs) > 1:
        fc.append("[comp]split=" + str(len(v_outs)) + "".join(f"[s_{o}]" for o in v_outs))
    else:
        fc.append(f"[comp]null[s_{v_outs[0]}]")

    def branch(name, res, bfps, enc):
        w, h = RESOLUTIONS.get(res, (W, H)) if res else (W, H)
        chain = []
        if (w, h) != (W, H):
            chain.append(f"scale={w}:{h}:flags=bicubic")
        if int(bfps) != fps:
            chain.append(f"fps={int(bfps)}")
        chain.append(f"format={_pixfmt(enc)}")
        fc.append(f"[s_{name}]{','.join(chain)}[v_{name}]")

    if "record" in outputs:
        rw, rh = RESOLUTIONS.get(s.rec_resolution, (W, H))
        if (rw, rh) == (W, H):
            branch("record", None, fps, s.rec_encoder)
        elif s.rec_encoder.endswith("_nvenc") and s.gpu_upscale:
            # upload the 4K picture once and let the GPU scale it to 8K right before the encoder
            gpu_dev = True
            fc.append(f"[s_record]format=nv12,hwupload_cuda,scale_cuda={rw}:{rh}:interp_algo=lanczos[v_record]")
        else:
            fc.append(f"[s_record]scale={rw}:{rh}:flags=bicubic,format={_pixfmt(s.rec_encoder)}[v_record]")
    if "stream" in outputs:
        branch("stream", s.stream_resolution, s.stream_fps, s.stream_encoder)
    if "replay" in outputs:
        branch("replay", s.replay_resolution, s.replay_fps, s.replay_encoder)
    if "preview" in outputs:
        fc.append(f"[s_preview]fps={max(1, int(s.preview_fps))},scale={_even(s.preview_width)}:-2:"
                  f"flags=fast_bilinear,format=rgb24[v_preview]")
    if vertical:
        if cam_top:
            fc += vertical_graph("cam_top", vbase, "vert0", s.vertical_crop_x_pct, cam=vcam)
        else:
            fc += vertical_graph(s.vertical_mode if s.vertical_mode != "cam_top" else "crop",
                                 "s_vertical", "vert0", s.vertical_crop_x_pct)
        fc.append(f"[vert0]fps={min(fps, 60)},format={_pixfmt(s.vertical_encoder)}[v_vertical]")

    if gpu_dev:
        args[1:1] = ["-init_hw_device", "cuda=cf", "-filter_hw_device", "cf"]
    if s.ff_drop_options:  # options this FFmpeg rejected on inputs (learned by auto-fix)
        drop = {"-" + o.lstrip("-") for o in s.ff_drop_options}
        kept, i = [], 0
        while i < len(args):
            if args[i] in drop and i + 1 < len(args):
                i += 2
                continue
            kept.append(args[i])
            i += 1
        args[:] = kept
    args += ["-filter_complex", ";".join(fc)]

    # ---------------------------------------------------------------- outputs
    split = int(s.rec_split_minutes or 0) * 60

    def file_out(path_base, suffix, kind):
        ext = s.rec_format
        if split:
            folder = os.path.dirname(path_base)
            pattern = os.path.join(folder, f"CastForge_%Y-%m-%d_%H-%M-%S{suffix}.{ext}")
            lst = os.path.join(runtime_dir, f"segments_{kind}_{int(time.time())}.txt")
            open(lst, "w").close()
            b.seg_lists.append((kind, lst, folder))
            a = ["-f", "segment", "-segment_time", str(split), "-reset_timestamps", "1",
                 "-segment_format", "mp4" if ext == "mp4" else "matroska", "-strftime", "1",
                 "-segment_list", lst, "-segment_list_type", "flat"]
            if ext == "mp4":
                a += ["-segment_format_options", "movflags=+frag_keyframe+empty_moov"]
            return a + [pattern]
        path = f"{path_base}{suffix}.{ext}"
        b.files.append((kind, path))
        return (["-movflags", "+frag_keyframe+empty_moov"] if ext == "mp4" else []) + [path]

    if "record" in outputs:
        if not rec_base:
            os.makedirs(s.rec_folder, exist_ok=True)
            rec_base = os.path.join(s.rec_folder, time.strftime("CastForge_%Y-%m-%d_%H-%M-%S"))
        args += ["-map", "[v_record]", "-map", "[a_record]"]
        args += _video_encoder_args(s.rec_encoder, int(s.rec_bitrate_mbps) * 1000, fps, live=False,
                                    kf_secs=split or None)
        args += ["-c:a", "aac", "-b:a", f"{s.rec_audio_kbps}k", "-ar", "48000"]
        args += file_out(rec_base, "", "main")
        if vertical:
            args += ["-map", "[v_vertical]", "-map", "[a_vertical]"]
            args += _video_encoder_args(s.vertical_encoder, int(s.vertical_bitrate_kbps), min(fps, 60),
                                        live=False, kf_secs=split or None)
            args += ["-c:a", "aac", "-b:a", "192k", "-ar", "48000"]
            args += file_out(rec_base, "_vertical", "vertical")
    if "stream" in outputs:
        sfps = int(s.stream_fps)
        args += ["-map", "[v_stream]", "-map", "[a_stream]"]
        args += _video_encoder_args(s.stream_encoder, int(s.stream_bitrate_kbps), sfps, live=True)
        args += ["-c:a", "aac", "-b:a", f"{s.stream_audio_kbps}k", "-ar", "48000",
                 "-output_ts_offset", f"{ts_offset:.3f}", "-f", "mpegts", "-flush_packets", "1",
                 f"tcp://127.0.0.1:{relay_port}"]
    if "replay" in outputs:
        replay_dir = replay_dir or os.path.join(runtime_dir, "replay")
        os.makedirs(replay_dir, exist_ok=True)
        rfps = int(s.replay_fps)
        wrap = int(s.replay_seconds) // 2 + 3
        args += ["-map", "[v_replay]", "-map", "[a_replay]"]
        args += _video_encoder_args(s.replay_encoder, int(s.replay_bitrate_kbps), rfps, live=False, kf_secs=2)
        args += ["-c:a", "aac", "-b:a", "192k", "-ar", "48000",
                 "-f", "segment", "-segment_time", "2", "-segment_wrap", str(wrap), "-reset_timestamps", "1",
                 "-segment_format", "mpegts", os.path.join(replay_dir, "replay_%03d.ts")]
    if "preview" in outputs:
        args += ["-map", "[v_preview]", "-an", "-c:v", "ppm", "-f", "image2pipe", "pipe:1"]
    if a_outs == ["meter"]:
        args += ["-map", "[a_meter]", "-f", "null", "-"]
    b.cmd = args
    return b


def redact(cmd: list, secrets: list) -> str:
    text = subprocess.list2cmdline(cmd)
    for sec in secrets:
        if sec and len(sec) > 3:
            text = text.replace(sec, "****")
    return text


# =========================================================================== replay clips
def save_replay(ff: str, replay_dir: str, seconds: int, out_path: str) -> str:
    """Join the newest buffered segments into an MP4 clip (no re-encode)."""
    segs = [p for p in glob.glob(os.path.join(replay_dir, "replay_*.ts")) if os.path.getsize(p) > 0]
    if not segs:
        raise RuntimeError("The replay buffer is still empty.")
    segs.sort(key=os.path.getmtime)
    cutoff = time.time() - seconds - 2
    chosen = [p for p in segs if os.path.getmtime(p) >= cutoff] or segs[-1:]
    lst = os.path.join(replay_dir, "concat.txt")
    with open(lst, "w", encoding="utf-8") as fh:
        for p in chosen:
            fh.write("file '" + p.replace("\\", "/").replace("'", "'\\''") + "'\n")
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    r = _run([ff, "-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst,
              "-c", "copy", "-movflags", "+faststart", out_path], timeout=120)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip()[-400:] or "Couldn't save the clip.")
    return out_path


def make_vertical_clip(ff: str, src: str, dst: str, mode: str, crop_x_pct: int, encoder: str) -> str:
    graph = vertical_graph("crop" if mode == "cam_top" else mode, "0:v", "v", crop_x_pct)
    enc = encoder if encoder else "libx264"
    a = [ff, "-hide_banner", "-loglevel", "error", "-y", "-i", src, "-filter_complex", ";".join(graph),
         "-map", "[v]", "-map", "0:a?"] + _video_encoder_args(enc, 12000, 60, live=False)[:2]
    a += ["-b:v", "12M", "-pix_fmt", _pixfmt(enc), "-c:a", "copy", "-movflags", "+faststart", dst]
    r = _run(a, timeout=600)
    if r.returncode != 0 and enc != "libx264":
        return make_vertical_clip(ff, src, dst, mode, crop_x_pct, "libx264")
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip()[-400:])
    return dst


# =========================================================================== session
STATS_RE = re.compile(r"frame=\s*(\d+).*?fps=\s*([\d.]+).*?time=\s*(\S+).*?bitrate=\s*(\S+)"
                      r"(?:.*?dup=\s*(\d+))?(?:.*?drop=\s*(\d+))?.*?speed=\s*(\S+)")


class Session:
    """Runs one FFmpeg process; drains its pipes; sends live commands."""

    def __init__(self, build: Build,
                 on_log: Callable[[str], None] = lambda l: None,
                 on_stats: Callable[[dict], None] = lambda s: None,
                 on_exit: Callable[[int, "Session"], None] = lambda c, s: None,
                 on_meter: Callable[[str, float, float], None] = lambda n, p, r: None):
        self.build = build
        self.cmd, self.outputs = build.cmd, set(build.outputs)
        self.on_log, self.on_stats, self.on_exit, self.on_meter = on_log, on_stats, on_exit, on_meter
        self.proc: Optional[subprocess.Popen] = None
        self.tail = deque(maxlen=300)
        self.latest_frame: Optional[bytes] = None
        self.frame_id = 0
        self.stopping = False
        self.started_at = 0.0
        self._cmdq: "queue.Queue" = queue.Queue()
        self._speed_hist: deque = deque()
        self._stdin_lock = threading.Lock()

    @property
    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self):
        self.started_at = time.time()
        self.proc = subprocess.Popen(
            self.cmd, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE if "preview" in self.outputs else subprocess.DEVNULL,
            stderr=subprocess.PIPE, bufsize=0, creationflags=NO_WINDOW)
        threading.Thread(target=self._read_stderr, daemon=True).start()
        if "preview" in self.outputs:
            threading.Thread(target=self._read_preview, daemon=True).start()
        threading.Thread(target=self._commands, daemon=True).start()
        threading.Thread(target=self._wait, daemon=True).start()

    # FFmpeg reads one key per ~100 ms, so commands are paced by a worker thread.
    def send(self, target: str, command: str, arg="", delay: float = 0.0):
        self._cmdq.put((target, command, str(arg), delay))

    def _commands(self):
        while True:
            item = self._cmdq.get()
            if item is None or not self.alive:
                return
            target, command, arg, delay = item
            if delay:
                time.sleep(delay)
            try:
                with self._stdin_lock:
                    self.proc.stdin.write(f"c{target} -1 {command} {arg}\n".encode())
                    self.proc.stdin.flush()
            except Exception:
                return
            time.sleep(0.12)

    def stop(self, timeout: float = 12.0):
        """Ask FFmpeg to finish cleanly ('q') so files are finalised."""
        self.stopping = True
        self._cmdq.put(None)
        p = self.proc
        if not p or p.poll() is not None:
            return
        try:
            with self._stdin_lock:
                p.stdin.write(b"q")
                p.stdin.flush()
                p.stdin.close()
        except Exception:
            pass
        try:
            p.wait(timeout)
        except subprocess.TimeoutExpired:
            p.terminate()
            try:
                p.wait(4)
            except subprocess.TimeoutExpired:
                p.kill()

    def _wait(self):
        code = self.proc.wait()
        self.on_exit(code, self)

    def _read_stderr(self):
        buf = b""
        stream = self.proc.stderr
        peak = rms = None
        while True:
            chunk = stream.read(8192)
            if not chunk:
                break
            buf += chunk
            parts = re.split(rb"[\r\n]", buf)
            buf = parts.pop()
            for raw in parts:
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                if line.startswith("lavfi.astats"):
                    try:
                        v = float(line.split("=", 1)[1])
                    except ValueError:
                        v = -120.0
                    if ".Peak_level" in line:
                        peak = v
                    else:
                        rms = v
                    continue
                if line.startswith("cfsrc="):
                    self.on_meter(line[6:], peak if peak is not None else -120.0,
                                  rms if rms is not None else -120.0)
                    peak = rms = None
                    continue
                if line.startswith("frame:") and "pts_time" in line:
                    continue
                if line.startswith(("Enter command", "Command reply")):
                    continue
                m = STATS_RE.search(line)
                if m:
                    st = {"frame": int(m.group(1)), "fps": float(m.group(2)),
                          "time": m.group(3), "bitrate": m.group(4),
                          "dup": int(m.group(5) or 0), "drop": int(m.group(6) or 0),
                          "speed": m.group(7)}
                    st["rspeed"] = self._recent_speed(m.group(3))
                    self.on_stats(st)
                else:
                    self.tail.append(line)
                    self.on_log(line)

    def _recent_speed(self, media: str):
        """Speed over the last ~6 s (media time gained / wall time passed). FFmpeg's own figure is
        averaged since start-up, so a capture card that takes seconds to start makes it look slow."""
        try:
            h, mi, sec = media.split(":")
            mt = int(h) * 3600 + int(mi) * 60 + float(sec)
        except ValueError:
            return None
        now = time.time()
        hist = self._speed_hist
        hist.append((now, mt))
        while len(hist) > 2 and now - hist[1][0] >= 6:
            hist.popleft()
        w0, m0 = hist[0]
        if now - w0 < 3:
            return None
        return max(0.0, (mt - m0) / (now - w0))

    def _read_preview(self):
        r = io.BufferedReader(self.proc.stdout, buffer_size=1 << 20)
        try:
            while True:
                magic = r.readline()
                if not magic:
                    break
                if magic.strip() != b"P6":
                    continue
                dims = r.readline()
                maxv = r.readline()
                w, h = map(int, dims.split())
                pixels = r.read(w * h * 3)
                if len(pixels) < w * h * 3:
                    break
                self.latest_frame = magic + dims + maxv + pixels
                self.frame_id += 1
        except Exception as e:  # never let the pipe back up the encoder
            self.on_log(f"[preview] {e}")
            try:
                while r.read(1 << 20):
                    pass
            except Exception:
                pass
