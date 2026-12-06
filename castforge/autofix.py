"""Auto-fix: turns FFmpeg errors and live health readings into concrete fixes.

GUI-free. Three entry points:
  diagnose(tail, build, s, encoders, ctx)  -> fixes for a crashed pipeline
  reduce_load(s, outputs)                  -> one quality step down when the PC can't keep up
  preflight(s, ff, encoders, filters, video_devs, audio_devs, free_bytes) -> (fixed, warnings)
Fixes change Settings (saved) or the per-run Context (temporary, e.g. a busy webcam).
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Callable, List

from .engine import (canvas_for, HW_SUFFIXES, RECORD_ENCODERS, RESOLUTIONS, STREAM_ENCODERS, Settings, is_h264)

RES_ORDER = ["8K (7680x4320)", "5K (5120x2880)", "4K (3840x2160)", "1440p (2560x1440)", "1080p (1920x1080)",
             "720p (1280x720)"]


@dataclass
class Context:
    """Temporary state for this app run (cleared when you restart outputs yourself)."""
    skip_sources: set = field(default_factory=set)      # source ids left out (device busy / missing)
    mute_audio: set = field(default_factory=set)        # "mic" / "desktop" left out
    failed_encoders: set = field(default_factory=set)
    history: list = field(default_factory=list)         # (time, description) of applied fixes

    def reset_temporary(self):
        self.skip_sources.clear()
        self.mute_audio.clear()


@dataclass
class Fix:
    text: str
    apply: Callable[[], None]


def _all_sources(s: Settings):
    for sc in s.scenes:
        for src in sc.sources:
            yield sc, src


def _next_encoder(role: str, s: Settings, encoders: dict, failed: set, need_8k: bool):
    cands = RECORD_ENCODERS if role in ("record", "replay") else STREAM_ENCODERS
    ok = [e for e in cands if e not in failed and (not encoders or encoders.get(e, {}).get("ok"))]
    if need_8k:
        ok8 = [e for e in ok if not is_h264(e) and (not encoders or encoders.get(e, {}).get("8k")
                                                   or e in ("libx265", "libsvtav1"))]
        hw8 = [e for e in ok8 if e.endswith(HW_SUFFIXES)]
        return (hw8 or [None])[0]          # 8K on the CPU would be far too slow
    hw = [e for e in ok if e.endswith(HW_SUFFIXES)]
    return (hw or ok or ["libx264"])[0]


def _step_down(res: str) -> str:
    i = RES_ORDER.index(res) if res in RES_ORDER else len(RES_ORDER) - 1
    return RES_ORDER[min(i + 1, len(RES_ORDER) - 1)]


# ======================================================================= crash diagnosis
def diagnose(tail: List[str], build, s: Settings, encoders: dict, ctx: Context) -> List[Fix]:
    text = "\n".join(tail)
    low = text.lower()
    fixes: List[Fix] = []

    # 1. an option this FFmpeg no longer accepts on inputs (the 2.1.0 capture-card error)
    for m in re.finditer(r"Option (\w+) \(.*?\) cannot be applied to input|Unrecognized option '(\w+)'", text):
        opt = m.group(1) or m.group(2)
        if opt and opt not in s.ff_drop_options:
            fixes.append(Fix(f"Removed the “-{opt}” option, which this FFmpeg version doesn't accept",
                             lambda o=opt: s.ff_drop_options.append(o)))
    if fixes:  # that is the root cause; the "can't open input" lines that follow are side effects
        return fixes

    # 2. capture card / webcam / mic busy, unplugged or refusing its mode
    for m in re.finditer(r"(video|audio)=([^:\n\r]+?)(?::|\.\s*$|\s*$)", text, re.M):
        kind, dev = m.group(1), m.group(2).strip().rstrip(".")
        near = text[max(0, m.start() - 200): m.end() + 300].lower()
        if not any(k in near for k in ("could not", "error", "i/o", "busy", "failed", "not find", "invalid")):
            continue
        if kind == "video":
            for sc, src in _all_sources(s):
                if src.kind == "webcam" and src.device == dev and src.id not in ctx.skip_sources:
                    if src.dev_size or src.dev_format:
                        fixes.append(Fix(f"“{src.name}”: switched its mode to Automatic (the chosen mode wouldn't start)",
                                         lambda x=src: (setattr(x, "dev_size", ""), setattr(x, "dev_format", ""),
                                                        setattr(x, "dev_fps", 0))))
                    else:
                        fixes.append(Fix(f"“{src.name}” ({dev}) wouldn't start – it's probably open in another app. "
                                         f"Left it out so everything else keeps working",
                                         lambda x=src: ctx.skip_sources.add(x.id)))
        else:
            for name, d in (("mic", s.mic_device), ("desktop", s.desktop_device)):
                if d == dev and name not in ctx.mute_audio:
                    fixes.append(Fix(f"{name.title()} audio device “{dev}” wouldn't open – left it out for now",
                                     lambda n=name: ctx.mute_audio.add(n)))

    # 2b. GPU upscaling (CUDA) not available → upscale on the CPU instead
    uses_cuda = "hwupload_cuda" in " ".join(getattr(build, "cmd", []))
    if s.gpu_upscale and uses_cuda and any(k in low for k in ("cuda", "hwupload", "scale_cuda", "device creation failed")):
        fixes.append(Fix("GPU upscaling to 8K isn't available here – switched to CPU upscaling",
                         lambda: setattr(s, "gpu_upscale", False)))
        return fixes

    # 3. display capture (DXGI) not available → GDI
    if any(k in low for k in ("ddagrab", "duplicateoutput", "desktop duplication", "d3d11")):
        for sc, src in _all_sources(s):
            if src.kind == "display" and src.capture_method != "gdigrab":
                fixes.append(Fix(f"“{src.name}”: switched to GDI capture (DXGI capture isn't available here)",
                                 lambda x=src: setattr(x, "capture_method", "gdigrab")))

    # 4. game capture can't find the game
    if "gfxcapture" in low:
        for sc, src in _all_sources(s):
            if src.kind == "game" and src.id not in ctx.skip_sources:
                fixes.append(Fix(f"“{src.name}”: the game window wasn't found – left out until you start the game "
                                 f"and press Apply", lambda x=src: ctx.skip_sources.add(x.id)))
    if "window" in low and "gdigrab" in low and ("can't find" in low or "cannot find" in low):
        for sc, src in _all_sources(s):
            if src.kind == "window" and src.id not in ctx.skip_sources:
                fixes.append(Fix(f"“{src.name}”: window not found – left out for now",
                                 lambda x=src: ctx.skip_sources.add(x.id)))

    # 5. missing image / video files
    for m in re.finditer(r"([A-Za-z]:[\\/][^\n:]*?|/[^\n:]+?): No such file or directory", text):
        path = m.group(1).strip()
        for sc, src in _all_sources(s):
            if src.kind in ("image", "video") and os.path.normcase(os.path.abspath(src.path)) == \
                    os.path.normcase(os.path.abspath(path)) and src.id not in ctx.skip_sources:
                fixes.append(Fix(f"“{src.name}”: file is missing – left out", lambda x=src: ctx.skip_sources.add(x.id)))

    # 6. a GPU encoder failed to open → next working encoder (and lower resolution if 8K isn't possible)
    roles = {"record": "rec_encoder", "stream": "stream_encoder", "replay": "replay_encoder",
             "vertical": "vertical_encoder"}
    bad = set(re.findall(r"\[(\w+_(?:nvenc|amf|qsv)|libx26[45]|libsvtav1) @", text))
    enc_fail = any(k in low for k in ("openencodesessionex", "no capable devices", "cannot load", "error while opening encoder",
                                      "could not open encoder", "nvenc", "amf", "mfx", "initializing output stream",
                                      "unknown encoder", "out of memory"))
    if enc_fail:
        unknown = re.findall(r"Unknown encoder '(\w+)'", text)
        bad |= set(unknown)
        if not bad:  # error without a name: blame the GPU encoders that are in use
            bad = {getattr(s, a) for a in roles.values() if getattr(s, a).endswith(HW_SUFFIXES)}
        for enc in sorted(bad):
            if enc in ctx.failed_encoders:
                continue
            ctx_failed = ctx.failed_encoders | {enc}
            for role, attr in roles.items():
                if getattr(s, attr) != enc:
                    continue
                w = RESOLUTIONS.get(s.rec_resolution, (0, 0))[0]
                need8 = role == "record" and w > 3840
                new = _next_encoder(role, s, encoders, ctx_failed, need8)
                if role == "record" and new is None:
                    new = _next_encoder(role, s, encoders, ctx_failed, False)
                    fixes.append(Fix(f"Recording: {enc} failed and no other encoder can do {s.rec_resolution} – "
                                     f"switched to {new} at 4K",
                                     lambda n=new: (setattr(s, "rec_encoder", n),
                                                    setattr(s, "rec_resolution", "4K (3840x2160)"))))
                elif new and new != enc:
                    fixes.append(Fix(f"{role.title()}: {enc} failed – switched to {new}",
                                     lambda a=attr, n=new: setattr(s, a, n)))
            if fixes:
                fixes.append(Fix("", lambda e=enc: ctx.failed_encoders.add(e)))

    # 7. can't write the recording file
    if any(k in low for k in ("permission denied", "no space left", "read-only file system")) and "record" in build.outputs:
        if "no space left" in low:
            fixes.append(Fix("The recording drive is full – recording stopped; free up space or change the folder",
                             lambda: setattr(s, "_stop_record", True)))
        else:
            home = os.path.join(os.path.expanduser("~"), "Videos", "CastForge")
            if os.path.normcase(s.rec_folder) != os.path.normcase(home):
                fixes.append(Fix(f"Couldn't write to {s.rec_folder} – recordings now go to {home}",
                                 lambda: setattr(s, "rec_folder", home)))
    return [f for f in fixes if f is not None]


# ======================================================================= performance
def reduce_load(s: Settings, outputs: set, severe: bool = False):
    """One step down in quality. Returns a description, or None when there's nothing left to lower.
    severe=True (running far below real time) jumps straight to settings that are known to be light."""
    W, H, _ = canvas_for(s, outputs)
    for sc in s.scenes:   # a capture card sending more pixels than needed is the cheapest thing to fix
        for src in sc.sources:
            if src.kind == "webcam" and src.dev_size:
                w, h = (int(x) for x in src.dev_size.split("x"))
                if w * h > W * H or (src.dev_format.endswith("mjpeg") and w * h > 1920 * 1080):
                    old = src.dev_size
                    src.dev_size, src.dev_format, src.dev_fps = "", "", 0
                    return f"“{src.name}”: capture mode {old} → Automatic (matched to your {W}x{H} canvas)"
    if severe and "record" in outputs:
        w = RESOLUTIONS.get(s.rec_resolution, (0, 0))[0]
        if s.compose_full_res and w > 3840:
            s.compose_full_res = False
            return "Scenes are now built at 4K and upscaled to 8K only for the recording"
        if w > 3840 and not (s.rec_encoder.endswith("_nvenc") and s.gpu_upscale):
            old, s.rec_resolution = s.rec_resolution, "4K (3840x2160)"
            return f"Recording resolution lowered {old.split()[0]} → 4K"
    if s.transition == "fade" and RESOLUTIONS.get(s.rec_resolution, (0, 0))[0] > 3840 and "record" in outputs:
        s.transition = "cut"
        return "Scene transition set to Cut (fades cost extra at 8K)"
    if "record" in outputs:
        if s.rec_fps > 30:
            old, s.rec_fps = s.rec_fps, 30
            return f"Recording frame rate lowered {old} → 30 fps"
        if s.rec_resolution != "1080p (1920x1080)" and s.rec_resolution in RES_ORDER[:4]:
            old, s.rec_resolution = s.rec_resolution, _step_down(s.rec_resolution)
            return f"Recording resolution lowered {old.split()[0]} → {s.rec_resolution.split()[0]}"
    if "replay" in outputs and s.replay_fps > 30:
        s.replay_fps = 30
        return "Replay buffer frame rate lowered to 30 fps"
    if "stream" in outputs:
        if s.stream_fps > 30:
            s.stream_fps = 30
            return "Stream frame rate lowered 60 → 30 fps"
        if s.stream_resolution in RES_ORDER[:4]:
            old, s.stream_resolution = s.stream_resolution, _step_down(s.stream_resolution)
            return f"Stream resolution lowered {old.split()[0]} → {s.stream_resolution.split()[0]}"
    if s.preview_fps > 5:
        s.preview_fps = 5
        return "Preview frame rate lowered to 5 fps"
    return None


def reduce_bitrate(s: Settings):
    if s.stream_bitrate_kbps <= 1500:
        return None
    old = s.stream_bitrate_kbps
    s.stream_bitrate_kbps = max(1500, int(old * 0.75 / 250) * 250)
    return f"Stream bitrate lowered {old} → {s.stream_bitrate_kbps} kbps (your upload couldn't keep up)"


# ======================================================================= pre-flight
def preflight(s: Settings, ff, encoders: dict, filters: set, video_devs: list, audio_devs: list,
              free_bytes: int, outputs: set):
    """Returns (fixed, warnings): lists of human-readable lines."""
    fixed, warn = [], []
    if not ff:
        warn.append("FFmpeg wasn't found – reinstall CastForge or run install_ffmpeg.bat.")
        return fixed, warn
    # sources
    for sc, src in _all_sources(s):
        tag = f"“{sc.name}” › “{src.name}”"
        if src.kind == "webcam" and video_devs and src.device not in video_devs:
            if len(video_devs) == 1:
                fixed.append(f"{tag}: device “{src.device}” not found – switched to “{video_devs[0]}”")
                src.device = video_devs[0]
            else:
                warn.append(f"{tag}: device “{src.device}” isn't plugged in (or is renamed). Pick it again with ✎.")
        if src.kind in ("image", "video") and not os.path.isfile(src.path):
            if src.visible:
                src.visible = False
                fixed.append(f"{tag}: file missing – source hidden")
        if src.kind == "game" and filters and "gfxcapture" not in filters:
            src.kind, src.capture_method = "display", "ddagrab"
            fixed.append(f"{tag}: this FFmpeg can't do game capture – changed to display capture")
        if src.kind == "display" and filters and "ddagrab" not in filters and src.capture_method != "gdigrab":
            src.capture_method = "gdigrab"
            fixed.append(f"{tag}: switched to GDI display capture (DXGI not available)")
    # audio
    for name in ("mic", "desktop"):
        on, dev = getattr(s, f"{name}_enabled"), getattr(s, f"{name}_device")
        if on and audio_devs and dev not in audio_devs:
            best = next((d for d in audio_devs if name == "mic" and "mic" in d.lower()), None) if name == "mic" else \
                next((d for d in audio_devs if any(k in d.lower() for k in ("stereo mix", "cable output"))), None)
            if best:
                setattr(s, f"{name}_device", best)
                fixed.append(f"{name.title()}: “{dev}” not found – switched to “{best}”")
            else:
                setattr(s, f"{name}_enabled", False)
                fixed.append(f"{name.title()}: “{dev}” not found – turned off")
    # encoders
    roles = (("record", "rec_encoder"), ("stream", "stream_encoder"), ("replay", "replay_encoder"),
             ("vertical", "vertical_encoder"))
    for role, attr in roles:
        enc = getattr(s, attr)
        if encoders and not encoders.get(enc, {}).get("ok"):
            need8 = role == "record" and RESOLUTIONS.get(s.rec_resolution, (0, 0))[0] > 3840
            new = _next_encoder(role, s, encoders, {enc}, need8) or _next_encoder(role, s, encoders, {enc}, False)
            setattr(s, attr, new)
            fixed.append(f"{role.title()} encoder {enc} doesn't work on this PC – switched to {new}")
    w = RESOLUTIONS.get(s.rec_resolution, (0, 0))[0]
    if w > 4096 and is_h264(s.rec_encoder):
        new = _next_encoder("record", s, encoders, set(), True)
        if new:
            s.rec_encoder = new
            fixed.append(f"Recording: H.264 can't do {s.rec_resolution.split()[0]} – switched to {new}")
        else:
            s.rec_resolution = "4K (3840x2160)"
            fixed.append("Recording: no encoder here can do 8K – lowered to 4K")
    elif w > 3840 and encoders and not encoders.get(s.rec_encoder, {}).get("8k") and s.rec_encoder.endswith(HW_SUFFIXES):
        new = _next_encoder("record", s, encoders, set(), True)
        if new and new.endswith(HW_SUFFIXES):
            s.rec_encoder = new
            fixed.append(f"Recording: switched to {new}, which supports {s.rec_resolution.split()[0]}")
        else:
            s.rec_resolution = "4K (3840x2160)"
            fixed.append("Recording: your GPU can't encode 8K – lowered to 4K")
    if not is_h264(s.stream_encoder):
        s.stream_encoder = _next_encoder("stream", s, encoders, set(), False)
        fixed.append(f"Streaming needs H.264 – switched to {s.stream_encoder}")
    # destinations
    for d in s.destinations:
        if not d.enabled:
            continue
        if d.key.lower().startswith(("rtmp://", "rtmps://")):  # full URL pasted into the key box
            url = d.key.strip()
            d.server, d.key = url.rsplit("/", 1)
            fixed.append(f"{d.name}: the full stream URL was in the key box – split into server + key")
        if d.server and re.match(r"^\s*[\w-]+(\.[\w-]+)+(:\d+)?(/|$)", d.server) and \
                not d.server.lower().startswith(("rtmp://", "rtmps://", "srt://")):
            d.server = "rtmp://" + d.server.strip().lstrip("/")
            fixed.append(f"{d.name}: added the missing rtmp:// to the server URL")
        if d.key != d.key.strip() or d.server != d.server.strip():
            d.key, d.server = d.key.strip(), d.server.strip()
            fixed.append(f"{d.name}: removed stray spaces from the server/key")
        if not d.key:
            d.enabled = False
            fixed.append(f"{d.name}: no stream key – switched off")
        if d.platform == "Twitch" and s.stream_bitrate_kbps > 8000:
            warn.append(f"{d.name}: Twitch usually caps at about 6000–8000 kbps; you're sending {s.stream_bitrate_kbps}.")
    # disk
    if "record" in outputs and free_bytes:
        mbps = s.rec_bitrate_mbps + (s.vertical_bitrate_kbps / 1000 if s.vertical_enabled else 0)
        minutes = free_bytes * 8 / (mbps * 1e6) / 60 if mbps else 1e9
        if minutes < 10:
            warn.append(f"Only about {int(minutes)} minutes of recording space left on the drive.")
    if s.last_upload_mbps and "stream" in outputs:
        n = max(1, len([d for d in s.destinations if d.enabled]))
        need = (s.stream_bitrate_kbps + s.stream_audio_kbps) * n / 1000 * 1.3
        if need > s.last_upload_mbps:
            per = int(s.last_upload_mbps / 1.3 / n * 1000 - s.stream_audio_kbps) // 250 * 250
            if per >= 1500:
                fixed.append(f"Stream bitrate lowered {s.stream_bitrate_kbps} → {per} kbps to fit your measured "
                             f"upload ({s.last_upload_mbps:.0f} Mbps for {n} destination(s))")
                s.stream_bitrate_kbps = per
            else:
                warn.append(f"Your upload ({s.last_upload_mbps:.0f} Mbps) is too slow for {n} destinations – "
                            f"switch some off.")
    return fixed, warn
