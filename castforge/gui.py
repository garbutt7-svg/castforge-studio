"""CastForge Studio – main window."""
from __future__ import annotations

import base64
import copy
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
from collections import deque
from tkinter import filedialog, messagebox, simpledialog, ttk

from . import __version__, autofix, config, dialogs, engine, platform_win, theme, updater
from .engine import (BuildError, Destination, HW_SUFFIXES, RECORD_ENCODERS, STREAM_ENCODERS, Scene, Session,
                     TextItem)
from .relay import Relay
from .theme import (ACCENT, AMBER, BG, FG, FONT, FONT_B, FONT_SMALL, GREEN, MUTED, PANEL, PANEL2, PANEL3, RED,
                    STATE_COLORS)
from .uploads import UploadManager

PERF_KEYS = ("rec_fps", "rec_resolution", "replay_fps", "stream_fps", "stream_resolution", "preview_fps",
             "transition", "compose_full_res")
SRC_GAME = "Game capture (recommended for games)"
SRC_WINDOW = "Window capture (GDI, older apps)"
SRC_TEST = "Test pattern"


def fmt_dur(sec: float) -> str:
    sec = int(max(0, sec))
    return f"{sec // 3600:02d}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


def write_atomic(path: str, text: str):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    for _ in range(5):  # FFmpeg may be reading the file at that instant on Windows
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.02)


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.s = config.load()
        self.ff = engine.find_ffmpeg(self.s.ffmpeg_path)
        self.filters: set = set()
        self.encoders: dict = {}
        self.session: Session | None = None
        self.relay: Relay | None = None
        self.stream_t0 = None
        self.want = {"record": False, "stream": False, "replay": False, "preview": False}
        self.busy = self.pending = self.force_restart = False
        self.monitors = platform_win.list_monitors()
        self.windows: list = []
        self.video_devs: list = []
        self.audio_devs: list = []
        self.rec_started = self.live_started = self.replay_started = None
        self.last_stats: dict = {}
        self.meters: dict = {}
        self.dest_status: dict = {}
        self.log_lines = deque(maxlen=4000)
        self.handled_files: set = set()
        self.sched_done: set = set()
        self.sched_started: dict = {}
        self.disk_warned = False
        self._photo = None
        self._shown_frame = -1
        self._jobs: dict = {}
        self._yt = None
        self.edit_layout = False
        self.pending_apply = False
        self.fixctx = autofix.Context()
        self.dev_modes: dict = {}         # capture device -> modes it supports (for Automatic)
        self.perf_backup = None           # quality settings before auto-fix lowered them
        self.fix_times: list = []
        self.slow_since = None
        self.last_reduce = 0.0
        self.net_snap = None
        self.net_snap_t = 0.0
        self.fix_banner_until = 0.0
        self.drag = None
        self.status_msg = tk.StringVar(value="Ready")
        self.uploads = UploadManager(self.get_youtube, lambda: self.s)
        self.chat_win = None
        self.tray = None

        theme.apply(root)
        root.title(f"{config.APP_NAME} {__version__}")
        root.configure(bg=BG)
        root.geometry("1440x900")
        root.minsize(1180, 760)
        ico = config.resource_path("icon.ico")
        try:
            if sys.platform.startswith("win") and os.path.isfile(ico):
                root.iconbitmap(ico)
            elif os.path.isfile(config.resource_path("icon.png")):
                root.iconphoto(True, tk.PhotoImage(file=config.resource_path("icon.png")))
        except tk.TclError:
            pass
        self._build_menu()
        self._build()
        self._load_into_ui()
        root.bind("<F8>", lambda e: self.toggle_preview())
        root.bind("<F9>", lambda e: self.toggle_record())
        root.bind("<F10>", lambda e: self.toggle_stream())
        root.bind("<Unmap>", self._on_unmap)
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        if platform_win.IS_WIN:
            self.tray = platform_win.Win32Integration(icon_path=ico)
            self.tray.set_hotkeys(self.s.hotkeys)
        self._tick()
        self._preview_loop()
        self._poll_events()
        threading.Thread(target=self._startup_probe, daemon=True).start()
        if not self.ff:
            root.after(400, self._ffmpeg_missing)
        if self.s.update_auto_check and self.s.update_source:
            root.after(4000, lambda: self.check_updates(False))
        root.after(1500, self._check_pending_update)

    # ================================================================== layout
    def _bigbtn(self, parent, text, cmd, color):
        return tk.Button(parent, text=text, command=cmd, bg=color, fg="white", activebackground=color,
                         activeforeground="white", relief="flat", font=FONT_B, bd=0, padx=8, pady=6, cursor="hand2",
                         disabledforeground="#888")

    def _build_menu(self):
        m = tk.Menu(self.root)
        fm = tk.Menu(m, tearoff=0)
        fm.add_command(label="Open recordings folder", command=self.open_rec_folder)
        fm.add_separator()
        fm.add_command(label="Install update from file…", command=self.install_update_from_file)
        fm.add_command(label="Check for updates", command=lambda: self.check_updates(True))
        fm.add_separator()
        fm.add_command(label="Quit", command=self.on_close)
        m.add_cascade(label="File", menu=fm)
        tm = tk.Menu(m, tearoff=0)
        tm.add_command(label="Live chat", command=self.open_chat)
        tm.add_command(label="YouTube uploads", command=lambda: dialogs.UploadsWindow(self))
        tm.add_command(label="Schedules…", command=lambda: dialogs.open_schedules(self))
        tm.add_command(label="Upload speed test", command=self.speed_test)
        tm.add_command(label="Check & fix setup…", command=lambda: self.run_preflight(None, manual=True))
        tm.add_command(label="Auto-fix log", command=self.open_fix_log)
        tm.add_command(label="FFmpeg log", command=self.open_log)
        tm.add_separator()
        tm.add_command(label="Settings…", command=lambda: dialogs.SettingsDialog(self))
        m.add_cascade(label="Tools", menu=tm)
        self.prof_menu = tk.Menu(m, tearoff=0, postcommand=self._fill_profiles_menu)
        m.add_cascade(label="Profiles", menu=self.prof_menu)
        hm = tk.Menu(m, tearoff=0)
        hm.add_command(label="About", command=lambda: messagebox.showinfo(
            "About", f"{config.APP_NAME} {__version__}\nStreaming & recording powered by FFmpeg.\n\n"
                     f"FFmpeg: {engine.ffmpeg_version(self.ff) if self.ff else 'not found'}"))
        m.add_cascade(label="Help", menu=hm)
        self.root.configure(menu=m)

    def _fill_profiles_menu(self):
        pm = self.prof_menu
        pm.delete(0, "end")
        pm.add_command(label="Save current settings as profile…", command=self.save_profile)
        profs = config.list_profiles()
        if profs:
            pm.add_separator()
            for p in profs:
                pm.add_command(label=f"Load “{p}”", command=lambda p=p: self.load_profile(p))
            pm.add_separator()
            dm = tk.Menu(pm, tearoff=0)
            for p in profs:
                dm.add_command(label=p, command=lambda p=p: self.delete_profile(p))
            pm.add_cascade(label="Delete", menu=dm)

    def _build(self):
        main = ttk.Frame(self.root, padding=8)
        main.pack(fill="both", expand=True)
        main.rowconfigure(0, weight=1)
        main.columnconfigure(0, weight=1)
        self.pv = tk.Canvas(main, bg="black", highlightthickness=1, highlightbackground=PANEL2)
        self.pv.grid(row=0, column=0, sticky="nsew")
        self.pv_img = self.pv.create_image(0, 0, anchor="nw")
        self.pv_text = self.pv.create_text(0, 0, fill=MUTED, font=("Segoe UI", 13), justify="center",
                                           text="Preview is off\n\nF8 preview · F9 record · F10 go live")
        self.pv.bind("<Configure>", lambda e: self._layout_preview())
        self.pv.bind("<ButtonPress-1>", self._drag_start)
        self.pv.bind("<B1-Motion>", self._drag_move)
        self.pv.bind("<ButtonRelease-1>", self._drag_end)
        self.pv.bind("<MouseWheel>", self._wheel)
        self.pv.bind("<Button-4>", lambda e: self._wheel(e, 120))
        self.pv.bind("<Button-5>", lambda e: self._wheel(e, -120))
        self.badges = tk.Frame(self.pv, bg="black")
        self.pv.create_window(10, 10, anchor="nw", window=self.badges)
        self.b_live = tk.Label(self.badges, text="● LIVE", bg=RED, fg="white", font=FONT_B, padx=8)
        self.b_rec = tk.Label(self.badges, text="● REC", bg="#9b1c1c", fg="white", font=FONT_B, padx=8)
        self.b_replay = tk.Label(self.badges, text="⟲ REPLAY", bg="#6b4fd8", fg="white", font=FONT_B, padx=8)
        self.b_scene = tk.Label(self.badges, text="", bg="#000000", fg=MUTED, font=FONT_SMALL, padx=6)

        docks = ttk.Frame(main)
        docks.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        for c, w in enumerate((2, 3, 3, 3, 2)):
            docks.columnconfigure(c, weight=w, uniform="d")
        self._dock_scenes(docks).grid(row=0, column=0, sticky="nsew", padx=(0, 5))
        self._dock_sources(docks).grid(row=0, column=1, sticky="nsew", padx=5)
        self._dock_audio(docks).grid(row=0, column=2, sticky="nsew", padx=5)
        self._dock_dests(docks).grid(row=0, column=3, sticky="nsew", padx=5)
        self._dock_controls(docks).grid(row=0, column=4, sticky="nsew", padx=(5, 0))

        sb = ttk.Frame(main)
        sb.grid(row=2, column=0, sticky="ew", pady=(6, 0))
        self.lbl_live = ttk.Label(sb, text="LIVE 00:00:00", style="Status.TLabel", width=14)
        self.lbl_rec = ttk.Label(sb, text="REC 00:00:00", style="Status.TLabel", width=14)
        self.lbl_perf = ttk.Label(sb, text="", style="Status.TLabel")
        self.lbl_disk = ttk.Label(sb, text="", style="Status.TLabel")
        self.lbl_live.pack(side="left")
        self.lbl_rec.pack(side="left", padx=(8, 0))
        self.lbl_perf.pack(side="left", padx=(14, 0))
        ttk.Label(sb, textvariable=self.status_msg, style="Status.TLabel").pack(side="right")
        self.lbl_fix = tk.Label(sb, text="", bg=BG, fg=AMBER, font=FONT_SMALL, cursor="hand2")
        self.lbl_fix.pack(side="right", padx=(0, 14))
        self.lbl_fix.bind("<Button-1>", lambda e: self.open_fix_log())
        self.lbl_disk.pack(side="right", padx=(0, 18))

    def _dock_scenes(self, parent):
        f = ttk.LabelFrame(parent, text="  SCENES  ", padding=8)
        f.columnconfigure(0, weight=1)
        f.rowconfigure(0, weight=1)
        self.lb_scenes = tk.Listbox(f, bg=PANEL2, fg=FG, selectbackground=ACCENT, activestyle="none",
                                    highlightthickness=0, bd=0, font=FONT, height=7, exportselection=False)
        self.lb_scenes.grid(row=0, column=0, sticky="nsew")
        self.lb_scenes.bind("<<ListboxSelect>>", lambda e: self._scene_clicked())
        self.lb_scenes.bind("<Double-1>", lambda e: self._edit_scene())
        bar = ttk.Frame(f, style="Panel.TFrame")
        bar.grid(row=1, column=0, sticky="ew", pady=(6, 0))
        for t, c in (("+", self._add_scene), ("✎", self._edit_scene), ("−", self._remove_scene),
                     ("↑", lambda: self._move_scene(-1)), ("↓", lambda: self._move_scene(1))):
            ttk.Button(bar, text=t, width=3, command=c).pack(side="left", padx=(0, 3))
        return f

    def _dock_sources(self, parent):
        f = ttk.LabelFrame(parent, text="  SOURCES  ", padding=8)
        f.columnconfigure(0, weight=1)
        f.rowconfigure(1, weight=1)
        self.lbl_src_scene = ttk.Label(f, text="", style="Muted.TLabel")
        self.lbl_src_scene.grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 4))
        self.lb_src = tk.Listbox(f, bg=PANEL2, fg=FG, selectbackground=ACCENT, activestyle="none",
                                 highlightthickness=0, bd=0, font=FONT, height=7, exportselection=False)
        self.lb_src.grid(row=1, column=0, sticky="nsew")
        self.lb_src.bind("<Double-1>", lambda e: self._edit_source())
        side = ttk.Frame(f, style="Panel.TFrame")
        side.grid(row=1, column=1, sticky="ns", padx=(4, 0))
        for t, c in (("+", self._add_source_menu), ("✎", self._edit_source), ("👁", self._toggle_source),
                     ("−", self._remove_source), ("↑", lambda: self._move_source(1)), ("↓", lambda: self._move_source(-1))):
            ttk.Button(side, text=t, width=3, command=c).pack(pady=(0, 2))
        bar = ttk.Frame(f, style="Panel.TFrame")
        bar.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        bar.columnconfigure((0, 1), weight=1)
        ttk.Button(bar, text="Copy to all scenes", command=self._copy_source_all).grid(row=0, column=0, sticky="ew", padx=(0, 2))
        self.btn_layout = ttk.Button(bar, text="✥ Edit layout", command=self.toggle_layout)
        self.btn_layout.grid(row=0, column=1, sticky="ew", padx=(2, 0))
        self.add_menu = tk.Menu(self.root, tearoff=0)
        for kind, label in engine.SOURCE_KINDS.items():
            self.add_menu.add_command(label=label, command=lambda k=kind: self._add_source(k))
        return f

    def _dock_audio(self, parent):
        f = ttk.LabelFrame(parent, text="  AUDIO MIXER  ", padding=8)
        f.columnconfigure(1, weight=1)
        self.v_mic_on, self.v_mic_dev, self.v_mic_vol = tk.BooleanVar(), tk.StringVar(), tk.IntVar()
        self.v_desk_on, self.v_desk_dev, self.v_desk_vol = tk.BooleanVar(), tk.StringVar(), tk.IntVar()
        self.audio_combos, self.meter_cv, self.mute_btns = [], {}, {}
        row = 0
        for name, label, on, dev, vol in (("mic", "Mic", self.v_mic_on, self.v_mic_dev, self.v_mic_vol),
                                          ("desktop", "Desktop", self.v_desk_on, self.v_desk_dev, self.v_desk_vol)):
            ttk.Checkbutton(f, text=label, variable=on, command=self._scene_changed).grid(row=row, column=0, sticky="w")
            cb = ttk.Combobox(f, textvariable=dev, state="readonly")
            cb.grid(row=row, column=1, columnspan=2, sticky="ew", padx=(6, 0))
            cb.bind("<<ComboboxSelected>>", lambda e: self._scene_changed())
            self.audio_combos.append(cb)
            mcv = tk.Canvas(f, height=8, bg=BG, highlightthickness=0)
            mcv.grid(row=row + 1, column=0, columnspan=3, sticky="ew", pady=(4, 0))
            self.meter_cv[name] = mcv
            ttk.Scale(f, from_=0, to=200, variable=vol, orient="horizontal",
                      command=lambda v, n=name, var=vol: (var.set(int(float(v))), self._volume_changed(n))
                      ).grid(row=row + 2, column=1, sticky="ew", padx=(6, 0))
            ttk.Label(f, textvariable=vol, width=4).grid(row=row + 2, column=2, padx=(4, 0))
            mb = tk.Button(f, text="🔊", width=3, relief="flat", bg=PANEL2, fg=FG, activebackground=PANEL3,
                           command=lambda n=name: self.toggle_mute(n))
            mb.grid(row=row + 2, column=0, sticky="w")
            self.mute_btns[name] = mb
            row += 3
        self.v_denoise, self.v_gate = tk.BooleanVar(), tk.BooleanVar()
        fl = ttk.Frame(f, style="Panel.TFrame")
        fl.grid(row=row, column=0, columnspan=3, sticky="w", pady=(6, 0))
        ttk.Checkbutton(fl, text="Mic noise suppression", variable=self.v_denoise, command=self._scene_changed).pack(side="left")
        ttk.Checkbutton(fl, text="Noise gate", variable=self.v_gate, command=self._scene_changed).pack(side="left", padx=(8, 0))
        bar = ttk.Frame(f, style="Panel.TFrame")
        bar.grid(row=row + 1, column=0, columnspan=3, sticky="ew", pady=(4, 0))
        ttk.Label(bar, text="Desktop audio: enable “Stereo Mix” or use VB-CABLE", style="Muted.TLabel").pack(side="left")
        ttk.Button(bar, text="↻", width=3, command=self._refresh_devices).pack(side="right")
        return f

    def _dock_dests(self, parent):
        f = ttk.LabelFrame(parent, text="  MULTISTREAM  ", padding=8)
        f.columnconfigure(0, weight=1)
        f.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(f, columns=("st", "name", "info"), show="headings", height=6, selectmode="browse")
        for c, t, w in (("st", "", 26), ("name", "Destination", 120), ("info", "Status", 150)):
            self.tree.heading(c, text=t)
            self.tree.column(c, width=w, anchor="w", stretch=c != "st")
        for state, col in STATE_COLORS.items():
            self.tree.tag_configure(state, foreground=col)
        self.tree.tag_configure("disabled", foreground=MUTED)
        self.tree.grid(row=0, column=0, sticky="nsew")
        self.tree.bind("<Double-1>", lambda e: self._edit_dest())
        bar = ttk.Frame(f, style="Panel.TFrame")
        bar.grid(row=1, column=0, sticky="ew", pady=(6, 0))
        for t, c in (("Add", self._add_dest), ("Edit", self._edit_dest), ("On/Off", self._toggle_dest),
                     ("Remove", self._remove_dest)):
            ttk.Button(bar, text=t, command=c).pack(side="left", padx=(0, 3))
        ttk.Button(f, text="Test upload speed", command=self.speed_test).grid(row=2, column=0, sticky="ew", pady=(4, 0))
        return f

    def _dock_controls(self, parent):
        f = ttk.LabelFrame(parent, text="  CONTROLS  ", padding=8)
        f.columnconfigure((0, 1), weight=1)
        self.btn_stream = self._bigbtn(f, "Start Streaming", self.toggle_stream, ACCENT)
        self.btn_rec = self._bigbtn(f, "Start Recording", self.toggle_record, PANEL3)
        self.btn_replay = self._bigbtn(f, "Start Replay Buffer", self.toggle_replay, PANEL3)
        self.btn_save = self._bigbtn(f, "💾 Save Replay", self.save_replay, "#6b4fd8")
        self.btn_prev = self._bigbtn(f, "Start Preview", self.toggle_preview, PANEL3)
        self.btn_stream.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 4))
        self.btn_rec.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(0, 4))
        self.btn_replay.grid(row=2, column=0, sticky="ew", pady=(0, 4), padx=(0, 2))
        self.btn_save.grid(row=2, column=1, sticky="ew", pady=(0, 4), padx=(2, 0))
        self.btn_prev.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        self.btn_apply = self._bigbtn(f, "⟳ Apply scene changes", self.apply_changes, AMBER)
        self.btn_apply.grid(row=6, column=0, columnspan=2, sticky="ew", pady=(4, 0))
        self.btn_apply.grid_remove()
        for i, (t, c) in enumerate((("Settings", lambda: dialogs.SettingsDialog(self)), ("Chat", self.open_chat),
                                    ("Uploads", lambda: dialogs.UploadsWindow(self)), ("Folder", self.open_rec_folder))):
            ttk.Button(f, text=t, command=c).grid(row=4 + i // 2, column=i % 2, sticky="ew", padx=2, pady=2)
        return f

    # ================================================================== settings <-> UI
    def display_options(self):
        return [f"Display {i + 1}: {w}×{h}{' (primary)' if p else ''}" for i, (x, y, w, h, p) in enumerate(self.monitors)]

    def window_choices(self):
        return [f"{t}  —  {e}" if e else t for t, e in self.windows]

    def _load_into_ui(self):
        s = self.s
        self.v_mic_on.set(s.mic_enabled); self.v_mic_dev.set(s.mic_device); self.v_mic_vol.set(s.mic_volume)
        self.v_desk_on.set(s.desktop_enabled); self.v_desk_dev.set(s.desktop_device); self.v_desk_vol.set(s.desktop_volume)
        self.v_denoise.set(s.mic_denoise); self.v_gate.set(s.mic_gate)
        self._refresh_scenes()
        self._refresh_tree()
        self._update_mute_buttons()



    def _collect(self) -> engine.Settings:
        s = self.s
        s.mic_enabled, s.mic_device = bool(self.v_mic_on.get()), self.v_mic_dev.get()
        s.mic_volume = int(self.v_mic_vol.get())
        s.desktop_enabled, s.desktop_device = bool(self.v_desk_on.get()), self.v_desk_dev.get()
        s.desktop_volume = int(self.v_desk_vol.get())
        s.mic_denoise, s.mic_gate = bool(self.v_denoise.get()), bool(self.v_gate.get())
        return copy.deepcopy(s)

    def _image_aspect(self, path):
        """height / width of an image or video file."""
        if not (path and os.path.isfile(path) and self.ff):
            return 9 / 16
        try:
            err = subprocess.run([self.ff, "-hide_banner", "-i", path], capture_output=True, text=True,
                                 creationflags=engine.NO_WINDOW, timeout=10).stderr
            m = re.search(r"Video:.*?, (\d{2,5})x(\d{2,5})", err)
            return int(m.group(2)) / int(m.group(1)) if m else 9 / 16
        except Exception:
            return 9 / 16

    def save(self):
        self._collect()
        try:
            config.save(self.s)
        except Exception as e:
            self._log(f"[config] save failed: {e}")

    # ================================================================== discovery
    def _startup_probe(self):
        if not self.ff:
            return
        self._status(f"FFmpeg {engine.ffmpeg_version(self.ff)}")
        try:
            self.filters = engine.available_filters(self.ff)
        except Exception:
            self.filters = set()
        if "ddagrab" not in self.filters:
            self._log("[info] No ddagrab in this FFmpeg (needs 6.0+); display capture will use GDI.")
        if "gfxcapture" not in self.filters:
            self._log("[info] No gfxcapture in this FFmpeg (needs 8.1+); Game capture unavailable.")
        self._refresh_devices()
        cache = os.path.join(config.config_dir(), "encoders.json")
        key = f"{self.ff}|{engine.ffmpeg_version(self.ff)}"
        try:
            with open(cache, encoding="utf-8") as fh:
                c = json.load(fh)
            if c.get("key") == key:
                self.encoders = c["encoders"]
        except Exception:
            pass
        if not self.encoders:
            self._status("Testing which encoders your GPU supports (first run only)…")
            self.encoders = engine.probe_all_encoders(self.ff, progress=self._status)
            self.save_encoder_cache()
        ok8 = [e for e, i in self.encoders.items() if i.get("8k") and e.endswith(HW_SUFFIXES)]
        self._status("Ready" + (f" – 8K GPU encoding: {', '.join(ok8)}" if ok8 else " – no 8K GPU encoder found"))
        self.root.after(0, self._auto_pick_encoders)

    def save_encoder_cache(self):
        try:
            with open(os.path.join(config.config_dir(), "encoders.json"), "w", encoding="utf-8") as fh:
                json.dump({"key": f"{self.ff}|{engine.ffmpeg_version(self.ff)}", "encoders": self.encoders}, fh)
        except Exception:
            pass

    def _auto_pick_encoders(self):
        if self.s.encoders_chosen or not self.encoders:
            return
        enc = self.encoders
        ok = lambda e: enc.get(e, {}).get("ok")
        hw8k = [e for e in RECORD_ENCODERS if e.endswith(HW_SUFFIXES) and enc.get(e, {}).get("8k")]
        hw_ok = [e for e in RECORD_ENCODERS if e.endswith(HW_SUFFIXES) and ok(e)]
        if hw8k:
            self.s.rec_encoder, self.s.rec_resolution = hw8k[0], "8K (7680x4320)"
        elif hw_ok:
            self.s.rec_encoder, self.s.rec_resolution = hw_ok[0], "4K (3840x2160)"
            self._status("No 8K-capable GPU encoder found – recording defaulted to 4K")
        else:
            self.s.rec_encoder, self.s.rec_resolution = "libx264", "1080p (1920x1080)"
            self._status("No GPU encoder found – using CPU encoding at 1080p")
        h264 = next((e for e in STREAM_ENCODERS if ok(e)), "libx264")
        self.s.stream_encoder = self.s.vertical_encoder = self.s.replay_encoder = h264
        self.s.encoders_chosen = True
        self.save()

    def _refresh_devices(self):
        def work():
            v, a = engine.list_dshow_devices(self.ff) if self.ff else ([], [])
            self.root.after(0, lambda: self._set_devices(v, a))
        threading.Thread(target=work, daemon=True).start()

    def _detect_modes(self, devices):
        try:
            with open(os.path.join(config.config_dir(), "device_modes.json"), encoding="utf-8") as fh:
                self.dev_modes.update({k: [tuple(m) for m in v] for k, v in json.load(fh).items()})
        except Exception:
            pass
        if self.session and self.session.alive:
            return
        found = False
        for dev in devices:
            modes = engine.list_dshow_modes(self.ff, dev) if self.ff else []
            if modes:
                self.dev_modes[dev] = modes
                found = True
        if found:
            try:
                with open(os.path.join(config.config_dir(), "device_modes.json"), "w", encoding="utf-8") as fh:
                    json.dump(self.dev_modes, fh)
            except OSError:
                pass

    def _set_devices(self, video, audio):
        used = {x.device for sc in self.s.scenes for x in sc.sources if x.kind == "webcam" and x.device}
        threading.Thread(target=self._detect_modes, args=([d for d in video if d in used],), daemon=True).start()
        self.video_devs, self.audio_devs = video, audio
        for cb in self.audio_combos:
            cb.configure(values=audio)
        if not self.v_mic_dev.get() and audio:
            self.v_mic_dev.set(next((d for d in audio if "mic" in d.lower()), audio[0]))
        if not self.v_desk_dev.get():
            self.v_desk_dev.set(next((d for d in audio if any(k in d.lower() for k in
                                                              ("stereo mix", "cable output", "what u hear", "loopback"))), ""))

    def _refresh_windows(self):
        self.windows = platform_win.list_windows()
        return self.window_choices()

    # ================================================================== scenes
    def _scene(self):
        self.s.active_scene = max(0, min(self.s.active_scene, len(self.s.scenes) - 1))
        return self.s.scenes[self.s.active_scene]

    def _refresh_scenes(self):
        self.lb_scenes.delete(0, "end")
        for sc in self.s.scenes:
            live = any(x.kind in engine.LIVE_KINDS for x in sc.sources)
            self.lb_scenes.insert("end", f" {'🎮' if live else '■'}  {sc.name}")
        a = self.s.active_scene
        if 0 <= a < len(self.s.scenes):
            self.lb_scenes.selection_clear(0, "end")
            self.lb_scenes.selection_set(a)
        self._refresh_sources()
        self._draw_layout_boxes()

    def _scene_clicked(self):
        sel = self.lb_scenes.curselection()
        if sel:
            self.switch_scene(sel[0])

    def switch_scene(self, idx):
        if not (0 <= idx < len(self.s.scenes)):
            return
        if idx == self.s.active_scene and self.session:
            self._refresh_scenes()
            return
        self.s.active_scene = idx
        self._refresh_scenes()
        sess = self.session
        if sess and sess.alive:
            b = sess.build
            if b.has_select and len(b.scene_names) == len(self.s.scenes):
                if b.has_fade:
                    for v in (-0.35, -0.7, -1.0):
                        sess.send("eq@fade", "brightness", v)
                    sess.send("eq@fade", "saturation", 0)
                    sess.send("streamselect@scn", "map", idx)
                    sess.send("eq@fade", "saturation", 1)
                    for v in (-0.7, -0.35, 0):
                        sess.send("eq@fade", "brightness", v)
                else:
                    sess.send("streamselect@scn", "map", idx)
            else:
                self._scene_changed()
        self._debounce("save", 800, self.save)

    def _add_scene(self):
        r = dialogs.NewSceneDialog(self.root, f"Scene {len(self.s.scenes) + 1}").run()
        if not r:
            return
        name, template, text = r
        mk = engine.make_source
        if template.startswith("Copy"):
            sc = copy.deepcopy(self._scene())
            sc.name = name
            for x in sc.sources:
                x.id = engine.new_id()
        elif template.startswith("Screen"):
            sc = engine.Scene(name, [mk("display", name="Screen")])
        elif template.startswith("Game"):
            sc = engine.Scene(name, [mk("game", name="Game")])
        elif template.startswith("Webcam"):
            sc = engine.Scene(name, [mk("color", name="Background"),
                                     mk("webcam", name="Webcam", device=self.video_devs[0] if self.video_devs else "",
                                        x_pct=5, y_pct=5, w_pct=90, h_pct=90)])
        elif template.startswith("Title"):
            sc = engine.Scene(name, [mk("color", name="Background"),
                                     mk("text", name="Title", text=text or name, size_pct=8, box=False, centered=True)])
        else:
            sc = engine.Scene(name, [])
        self.s.scenes.append(sc)
        self.s.active_scene = len(self.s.scenes) - 1
        self._scenes_structure_changed()
        if template.startswith(("Game", "Webcam")):
            self._edit_source(sc.sources[-1])

    def _edit_scene(self):
        sel = self.lb_scenes.curselection()
        if sel:
            sc = self.s.scenes[sel[0]]
            name = simpledialog.askstring("Rename scene", "Scene name:", initialvalue=sc.name, parent=self.root)
            if name and name.strip():
                sc.name = name.strip()
                self._scenes_structure_changed()

    def _remove_scene(self):
        sel = self.lb_scenes.curselection()
        if sel and len(self.s.scenes) > 1 and messagebox.askyesno("Remove scene", f"Remove “{self.s.scenes[sel[0]].name}”?"):
            del self.s.scenes[sel[0]]
            self.s.active_scene = min(self.s.active_scene, len(self.s.scenes) - 1)
            self._scenes_structure_changed()

    def _move_scene(self, d):
        sel = self.lb_scenes.curselection()
        if sel and 0 <= sel[0] + d < len(self.s.scenes):
            i = sel[0]
            sc = self.s.scenes
            sc[i], sc[i + d] = sc[i + d], sc[i]
            if self.s.active_scene in (i, i + d):
                self.s.active_scene = i + d if self.s.active_scene == i else i
            self._scenes_structure_changed()

    def _scenes_structure_changed(self):
        self._refresh_scenes()
        self.save()
        self._scene_changed()


    # ================================================================== sources
    def _refresh_sources(self):
        sc = self._scene()
        self.lbl_src_scene.configure(text=f"in “{sc.name}” – top layer first")
        sel = self.lb_src.curselection()
        self.lb_src.delete(0, "end")
        icons = {"display": "🖥", "game": "🎮", "window": "🪟", "webcam": "📷", "image": "🖼", "video": "🎞",
                 "text": "T", "clock": "🕒", "color": "■", "test": "▦"}
        for n, src in enumerate(reversed(sc.sources)):
            self.lb_src.insert("end", f" {icons.get(src.kind, '•')}  {src.name}" + ("" if src.visible else "   (hidden)"))
            if not src.visible:
                self.lb_src.itemconfigure(n, fg=MUTED)
        if sel and sel[0] < len(sc.sources):
            self.lb_src.selection_set(sel[0])

    def _sel_source(self):
        sel = self.lb_src.curselection()
        if not sel:
            return None
        return len(self._scene().sources) - 1 - sel[0]

    def _select_source(self, idx):
        n = len(self._scene().sources) - 1 - idx
        self.lb_src.selection_clear(0, "end")
        if n >= 0:
            self.lb_src.selection_set(n)

    def _add_source_menu(self):
        self.add_menu.tk_popup(self.root.winfo_pointerx(), self.root.winfo_pointery())

    def _add_source(self, kind):
        src = engine.make_source(kind)
        if kind == "webcam" and self.video_devs:
            src.device = self.video_devs[0]
        r = dialogs.SourceDialog(self, src, new=True).run()
        if r:
            self._scene().sources.append(r)
            self._sources_changed()
            self._select_source(len(self._scene().sources) - 1)

    def _edit_source(self, src=None):
        sc = self._scene()
        idx = sc.sources.index(src) if src is not None else self._sel_source()
        if idx is None:
            return
        old = sc.sources[idx]
        r = dialogs.SourceDialog(self, copy.deepcopy(old)).run()
        if not r:
            return
        sc.sources[idx] = r
        changed = {k for k in vars(r) if getattr(r, k) != getattr(old, k)}
        sess = self.session
        if changed <= {"name"}:
            self._sources_changed(structural=False)
        elif changed <= {"text", "name"} and sess and sess.alive and r.id in sess.build.text_files \
                and self.s.active_scene in sess.build.live_scenes:
            write_atomic(sess.build.text_files[r.id], r.text)    # updates on screen immediately
            self._sources_changed(structural=len(r.text) > len(old.text))
        else:
            self._sources_changed()
        self._select_source(idx)

    def _toggle_source(self):
        idx = self._sel_source()
        if idx is None:
            return
        src = self._scene().sources[idx]
        src.visible = not src.visible
        k = self.s.active_scene
        sess = self.session
        if sess and sess.alive and (k, src.id) in sess.build.overlays and k in sess.build.live_scenes:
            W, H, _ = sess.build.canvas
            bw, bh = sess.build.overlays[(k, src.id)]
            x, y = engine.overlay_pos(src, W, H, bw, bh)
            sess.send(f"overlay@o{k}_{src.id}", "x", x)
            sess.send(f"overlay@o{k}_{src.id}", "y", y)
            self._sources_changed(structural=False)
        else:
            self._sources_changed()
        self._select_source(idx)

    def _remove_source(self):
        idx = self._sel_source()
        if idx is not None and messagebox.askyesno("Remove source", f"Remove “{self._scene().sources[idx].name}” "
                                                                    f"from this scene?"):
            del self._scene().sources[idx]
            self._sources_changed()

    def _move_source(self, d):
        idx = self._sel_source()
        srcs = self._scene().sources
        if idx is not None and 0 <= idx + d < len(srcs):
            srcs[idx], srcs[idx + d] = srcs[idx + d], srcs[idx]
            self._sources_changed()
            self._select_source(idx + d)

    def _copy_source_all(self):
        idx = self._sel_source()
        if idx is None:
            return
        src = self._scene().sources[idx]
        n = 0
        for k, sc in enumerate(self.s.scenes):
            if k != self.s.active_scene:
                c = copy.deepcopy(src)
                c.id = engine.new_id()
                sc.sources.append(c)
                n += 1
        self._status(f"“{src.name}” added to {n} other scene(s)")
        self._sources_changed()

    def _sources_changed(self, structural=True):
        self._refresh_scenes()
        self._debounce("save", 600, self.save)
        if structural:
            self._scene_changed()

    def apply_changes(self):
        self.fixctx.reset_temporary()      # retry anything auto-fix left out (e.g. the game is running now)
        self.pending_apply = False
        self.btn_apply.grid_remove()
        self.apply(force=True)

    # ================================================================== outputs
    def toggle_preview(self):
        self.want["preview"] = not self.want["preview"]
        self.apply()

    def _starting(self, output) -> bool:
        """Before starting an output: retry left-out devices if idle, then check & fix the setup."""
        if not any(self.want[k] for k in ("record", "stream", "replay")):
            self.fixctx.reset_temporary()
        return self.run_preflight({output} | {k for k, v in self.want.items() if v})

    def toggle_record(self):
        if self.want["record"]:
            self.want["record"] = False
        else:
            if not self._starting("record"):
                return
            if self._others_running("record") and not self._confirm_restart("Starting a recording"):
                return
            self.want["record"] = True
        self.apply()

    def toggle_replay(self):
        if not self.want["replay"] and not self._starting("replay"):
            return
        if not self.want["replay"] and self._others_running("replay") and not self._confirm_restart("Starting the replay buffer"):
            return
        self.want["replay"] = not self.want["replay"]
        self.apply()

    def toggle_stream(self):
        if self.want["stream"]:
            if not messagebox.askyesno("Stop streaming", "End the live stream on all destinations?"):
                return
            self.want["stream"] = False
        else:
            dests = [d for d in self.s.destinations if d.enabled and d.server.strip() and d.key.strip()]
            if not dests:
                messagebox.showerror("Can't go live", "Add at least one enabled destination with a server URL and stream key.")
                return
            if not self._starting("stream"):
                return
            if self._others_running("stream") and not self._confirm_restart("Going live"):
                return

            def go():
                self.want["stream"] = True
                self.apply()
            self._refresh_account_keys(go)
            return
        self.apply()

    def _others_running(self, exclude):
        return any(v for k, v in self.want.items() if k not in (exclude, "preview"))

    def _confirm_restart(self, what):
        return messagebox.askyesno(
            "Quick pipeline restart",
            f"{what} restarts the capture pipeline for about a second.\n\n"
            "• A running recording continues in a new file\n• A live stream keeps its connection "
            "(viewers see a 1-second freeze)\n\nContinue?")

    def _scene_changed(self):
        """Structural change: restart the preview straight away, or offer Apply while live/recording."""
        sess = self.session
        if sess and sess.alive and sess.outputs == {"preview"}:
            self._debounce("scene", 500, lambda: self.apply(force=True))
        elif sess and sess.alive:
            self.pending_apply = True
            self.btn_apply.grid()
            self._status("Scene changes ready – click “Apply scene changes” (about a 1-second freeze)")
        self._debounce("save", 800, self.save)

    def _debounce(self, key, ms, fn):
        if key in self._jobs:
            self.root.after_cancel(self._jobs[key])
        self._jobs[key] = self.root.after(ms, fn)

    def apply(self, force=False):
        if self.busy:
            self.pending = True
            self.force_restart |= force
            return
        desired = {k for k, v in self.want.items() if v}
        cur = self.session.outputs if (self.session and self.session.alive) else set()
        if cur == desired and not force:
            self._refresh_buttons()
            return
        if desired and not self.ff:
            self._ffmpeg_missing()
            self.want = {k: False for k in self.want}
            self._refresh_buttons()
            return
        snap = self._collect()
        build, rec_base = None, None
        rt = config.runtime_dir()
        replay_dir = os.path.join(rt, "replay")
        if "stream" in desired and not self.relay:
            self.relay = Relay(self.ff, self._on_dest_status, self._log)
            self.relay.set_destinations(snap.destinations)
            self.stream_t0 = time.time()
        if desired:
            if "record" in desired:
                try:
                    os.makedirs(snap.rec_folder, exist_ok=True)
                except OSError as e:
                    messagebox.showerror("Recording folder", str(e))
                    self.want["record"] = False
                    self._refresh_buttons()
                    return
                rec_base = os.path.join(snap.rec_folder, time.strftime("CastForge_%Y-%m-%d_%H-%M-%S"))
            if "replay" in desired and "replay" not in cur:
                for p in glob.glob(os.path.join(replay_dir, "replay_*.ts")):
                    try:
                        os.remove(p)
                    except OSError:
                        pass
            texts = {i: (time.strftime("%H:%M:%S") if t.kind == "clock" else t.text) for i, t in enumerate(snap.texts)}
            try:
                build = engine.build_command(
                    snap, desired, ffmpeg=self.ff, runtime_dir=rt, rec_base=rec_base,
                    relay_port=self.relay.port if self.relay else None,
                    ts_offset=(time.time() - self.stream_t0) if self.stream_t0 else 0.0,
                    replay_dir=replay_dir, text_values=texts, filters=self.filters or None,
                    skip_sources=self.fixctx.skip_sources, mute_audio=self.fixctx.mute_audio,
                    device_modes=self.dev_modes)
            except BuildError as e:
                messagebox.showerror("Can't start", str(e))
                for k in desired - cur:
                    self.want[k] = False
                if "stream" not in cur and self.relay:
                    self.relay.close()
                    self.relay, self.stream_t0 = None, None
                self._refresh_buttons()
                return
        self.busy = True
        self._status("Starting…" if desired else "Stopping…")
        self._refresh_buttons()
        old = self.session
        secrets = [d.key for d in snap.destinations]
        close_relay = self.relay if "stream" not in desired else None

        def work():
            if old:
                old.stop()
                self._files_finished(old)
            if close_relay:
                close_relay.close()
            new, err = None, None
            if build:
                self._log("\n$ " + engine.redact(build.cmd, secrets))
                for dev, mode in build.chosen_modes.items():
                    self._log(f"[capture] {dev}: Automatic picked {mode}")
                for aud, dev in build.paired_audio.items():
                    self._log(f"[capture] “{aud}” opened together with “{dev}” so sound and picture share one clock")
                new = Session(build, on_log=self._log, on_stats=self._on_stats, on_exit=self._on_exit,
                              on_meter=self._on_meter)
                try:
                    new.start()
                except Exception as e:
                    err, new = str(e), None
            self.root.after(0, lambda: self._applied(new, desired, err, close_relay))

        threading.Thread(target=work, daemon=True).start()

    def _applied(self, new, desired, err, closed_relay):
        self.session = new
        self.busy = False
        if not (desired & {"record", "stream", "replay"}) and self.perf_backup:
            for k, v in self.perf_backup.items():      # auto-fix quality cuts last for one session only
                setattr(self.s, k, v)
            self.perf_backup = None
            self._note_fix("Your normal quality settings are back (the lower ones were only for that session)")
            self.save()
        if new:
            self.pending_apply = False
            self.btn_apply.grid_remove()
        if closed_relay is not None and closed_relay is self.relay:
            self.relay, self.stream_t0 = None, None
            self.dest_status.clear()
            self._refresh_tree()
        now = time.time()
        self.rec_started = (self.rec_started or now) if "record" in desired and new else None
        self.live_started = (self.live_started or now) if "stream" in desired and new else None
        self.replay_started = (self.replay_started or now) if "replay" in desired and new else None
        if err:
            messagebox.showerror("Couldn't start FFmpeg", err)
            self.want = {k: False for k in self.want}
        elif new and new.proc.poll() is not None:
            self._handle_crash(new)
        else:
            self._status("Live" if "stream" in desired else "Recording" if "record" in desired
                         else "Replay buffer on" if "replay" in desired else "Previewing" if desired else "Stopped")
        self._refresh_buttons()
        self._layout_preview()
        self._update_tray()
        if self.pending:
            force, self.pending, self.force_restart = self.force_restart, False, False
            self.apply(force=force)

    def _on_exit(self, code, sess):
        if not sess.stopping:
            self.root.after(300, lambda: self._handle_crash(sess))

    def _handle_crash(self, sess):
        if getattr(sess, "_handled", False) or sess is not self.session:
            return
        sess._handled = True
        self.session = None
        self._files_finished(sess)
        if self._try_autofix(sess):
            return
        self.want = {k: False for k in self.want}
        if self.relay:
            self.relay.close()
            self.relay, self.stream_t0 = None, None
        self.rec_started = self.live_started = self.replay_started = None
        self._refresh_buttons()
        tail = "\n".join(list(sess.tail)[-12:]) or "(no output)"
        low = tail.lower()
        hint = ""
        if "gfxcapture" in low:
            hint = "\n\nTip: start the game first and pick it again (↻), or use Display capture."
        elif "ddagrab" in low or "duplicat" in low:
            hint = "\n\nTip: switch Display capture method to “GDI – compatible”."
        elif any(k in low for k in ("nvenc", "amf", "qsv", "encoder")):
            hint = "\n\nTip: pick a different encoder or a lower resolution in Settings."
        elif "dshow" in low or "could not" in low:
            hint = "\n\nTip: a webcam/mic may be in use by another app, or unplugged. Refresh devices."
        self._status("Stopped (error)")
        messagebox.showerror("FFmpeg stopped", f"Exit code {sess.proc.returncode}\n\n{tail[-1500:]}{hint}")

    # ================================================================== connected accounts
    def fetch_account_key(self, platform, interactive=False, on_code=None, cancel=None):
        """Returns (server, key, name). Runs in a worker thread. Signs in first when interactive."""
        from . import accounts
        s = self.s
        if platform == "youtube":
            yt = self.get_youtube()
            if not yt:
                raise accounts.AccountError("Connect YouTube first: Settings → YouTube & Chat → Connect.")
            return accounts.youtube_fetch(yt)
        if platform == "twitch":
            if not s.twitch_client_id:
                raise accounts.AccountError("Add your Twitch Client ID in Settings → Accounts first.")
            tok = None
            if s.twitch_token:
                try:
                    tok = accounts.twitch_refresh(s.twitch_client_id, s.twitch_token)
                except accounts.AccountError:
                    if not interactive:
                        raise
            if tok is None:
                start = accounts.twitch_device_start(s.twitch_client_id)
                if on_code:
                    on_code(start.get("user_code", ""))
                tok = accounts.twitch_device_wait(s.twitch_client_id, start, cancel)
            s.twitch_token = tok.get("refresh_token", s.twitch_token)
            self.root.after(0, self.save)
            return accounts.twitch_fetch(s.twitch_client_id, tok["access_token"])
        if platform == "kick":
            if not (s.kick_client_id and s.kick_client_secret):
                raise accounts.AccountError("Add your Kick Client ID and Secret in Settings → Accounts first.")
            tok = None
            if s.kick_token:
                try:
                    tok = accounts.kick_refresh(s.kick_client_id, s.kick_client_secret, s.kick_token)
                except accounts.AccountError:
                    if not interactive:
                        raise
            if tok is None:
                tok = accounts.kick_sign_in(s.kick_client_id, s.kick_client_secret)
            s.kick_token = tok.get("refresh_token", s.kick_token)
            self.root.after(0, self.save)
            return accounts.kick_fetch(tok["access_token"])
        raise accounts.AccountError("This platform has no account connection – paste its stream key instead.")

    def _refresh_account_keys(self, then):
        """Before going live: fetch fresh keys for destinations linked to an account (keys can be reset)."""
        linked = [d for d in self.s.destinations if d.enabled and d.account]
        if not linked:
            then()
            return
        self._status("Getting stream keys from your accounts…")

        def work():
            notes = []
            for d in linked:
                try:
                    server, key, _ = self.fetch_account_key(d.account)
                    if (server, key) != (d.server, d.key):
                        d.server, d.key = server, key
                        notes.append(f"{d.name}: stream key updated from your account")
                except Exception as e:
                    notes.append(f"{d.name}: couldn't refresh the key from your account ({e}) – using the saved one")
            def done():
                for n in notes:
                    self._note_fix(n)
                self.save()
                self._refresh_tree()
                then()
            self.root.after(0, done)
        threading.Thread(target=work, daemon=True).start()

    # ================================================================== auto-fix
    def _note_fix(self, text):
        if not text:
            return
        self.fixctx.history.append((time.strftime("%H:%M:%S"), text))
        self._log("[auto-fix] " + text)
        self.lbl_fix.configure(text="🛠 " + (text if len(text) < 90 else text[:87] + "…"))
        self.fix_banner_until = time.time() + 25

    def _try_autofix(self, sess) -> bool:
        """Diagnose a crash, apply fixes and restart with the same outputs. True if it took over."""
        if not self.s.autofix_enabled:
            return False
        now = time.time()
        self.fix_times = [x for x in self.fix_times if now - x < 120]
        if len(self.fix_times) >= 4:               # don't loop forever on something we can't fix
            self._note_fix("Gave up after several automatic restarts – see the error message")
            return False
        fixes = autofix.diagnose(list(sess.tail), sess.build, self.s, self.encoders, self.fixctx)
        if not fixes:
            if any(now - x < 60 for x in self.fix_times) or now - sess.started_at < 3:
                return False                       # unknown error that repeats → show it
            fixes = [autofix.Fix("FFmpeg stopped unexpectedly – restarted it", lambda: None)]
        for f in fixes:
            try:
                f.apply()
            except Exception as e:
                self._log(f"[auto-fix] {e}")
            self._note_fix(f.text)
        if getattr(self.s, "_stop_record", False):
            self.s._stop_record = False
            self.want["record"] = False
            messagebox.showwarning("Recording stopped", "The recording drive is full. Free up space or choose another "
                                                        "folder in Settings → Recording.")
        self.fix_times.append(now)
        self.save()
        self._refresh_scenes()
        self._status("Auto-fix applied – restarting…")
        self.root.after(800, lambda: self.apply(force=True))
        return True

    def run_preflight(self, outputs, manual=False) -> bool:
        """Check & fix the setup. Returns False if the user decided not to continue."""
        if not (self.s.autofix_enabled or manual):
            return True
        self._collect()
        free = 0
        try:
            free = shutil.disk_usage(self.s.rec_folder if os.path.isdir(self.s.rec_folder)
                                     else os.path.expanduser("~")).free
        except OSError:
            pass
        outs = outputs if outputs is not None else {"record", "stream"}
        fixed, warn = autofix.preflight(self.s, self.ff, self.encoders, self.filters, self.video_devs,
                                        self.audio_devs, free, outs)
        for f in fixed:
            self._note_fix(f)
        if fixed:
            self.save()
            self._load_into_ui()
            self._refresh_tree()
            if self.relay:
                self.relay.set_destinations(self.s.destinations)
        if manual:
            lines = ([f"✓ Fixed: {x}" for x in fixed] + [f"⚠ {x}" for x in warn]) or ["✓ Everything looks good."]
            messagebox.showinfo("Check & fix setup", "\n\n".join(lines))
            return True
        if warn:
            return messagebox.askyesno("Before you start", "\n\n".join(f"⚠ {x}" for x in warn) +
                                       "\n\nStart anyway?")
        return True

    def _watchdog(self, now):
        """Lower quality when the PC or the upload can't keep up (only while recording/streaming)."""
        sess = self.session
        if not (sess and sess.alive) or self.busy or not (sess.outputs & {"record", "stream", "replay"}):
            self.slow_since = None
            self.net_snap = None
            return
        st = self.last_stats
        speed = st.get("rspeed")
        if speed is None:          # not enough history yet → don't judge
            self.slow_since = None
            return
        severe = speed < 0.5
        age = now - sess.started_at
        if self.s.autofix_quality and speed < 0.93 and age > (8 if severe else 15):
            self.slow_since = self.slow_since or now
            wait, cool = (5, 20) if severe else (12, 60)
            if now - self.slow_since > wait and now - self.last_reduce > cool:
                if self.perf_backup is None:
                    self.perf_backup = {k: getattr(self.s, k) for k in PERF_KEYS}
                desc = autofix.reduce_load(self.s, sess.outputs, severe)
                self.slow_since, self.last_reduce = None, now
                if desc:
                    self._note_fix(desc + " (your PC couldn't keep up)")
                    self.save()
                    self.apply(force=True)
                    return
        else:
            self.slow_since = None
        if self.s.autofix_bitrate and self.relay and now - self.net_snap_t >= 20:
            health = self.relay.health()
            prev, self.net_snap, self.net_snap_t = self.net_snap, health, now
            if prev and health and now - self.last_reduce > 90:
                struggling = [n for n, (state, drop, rec) in health.items()
                              if n in prev and (drop > prev[n][1] or rec >= prev[n][2] + 2)]
                if struggling and len(struggling) == len(health):   # all of them → it's your upload
                    desc = autofix.reduce_bitrate(self.s)
                    self.last_reduce = now
                    if desc:
                        self._note_fix(desc)
                        self.save()
                        self.apply(force=True)

    def open_fix_log(self):
        hist = self.fixctx.history
        text = "\n".join(f"{t}  {d}" for t, d in hist[-40:]) or "Nothing has needed fixing yet."
        messagebox.showinfo("Auto-fix log", text)

    # ================================================================== finished files → uploads
    def _files_finished(self, sess):
        b = sess.build
        done = [(k, p) for k, p in b.files]
        for kind, lst, folder in b.seg_lists:
            done += self._read_seg_list(kind, lst, folder)
        for kind, path in done:
            self._file_done(kind, path)

    def _read_seg_list(self, kind, lst, folder):
        out = []
        try:
            with open(lst, encoding="utf-8") as fh:
                for line in fh:
                    name = line.strip()
                    if name:
                        out.append((kind, name if os.path.isabs(name) else os.path.join(folder, name)))
        except OSError:
            pass
        return out

    def _file_done(self, kind, path):
        if path in self.handled_files or not os.path.isfile(path) or os.path.getsize(path) < 1024:
            return
        self.handled_files.add(path)
        s = self.s
        if not s.yt_token:
            return
        if (kind == "main" and s.yt_upload_main) or (kind == "vertical" and s.yt_upload_vertical):
            self.uploads.add(path, kind)

    def get_youtube(self):
        if not (self.s.yt_token and os.path.isfile(self.s.yt_client_secret)):
            return None
        if self._yt is None:
            from .youtube import YouTube
            try:
                self._yt = YouTube(self.s.yt_client_secret, self.s.yt_token)
            except Exception as e:
                self._log(f"[youtube] {e}")
                return None
        return self._yt

    # ================================================================== replay
    def save_replay(self):
        sess = self.session
        if not (sess and sess.alive and "replay" in sess.outputs):
            self._status("Start the replay buffer first")
            return
        s = copy.deepcopy(self.s)
        out = os.path.join(s.rec_folder, "Clips", time.strftime("Clip_%Y-%m-%d_%H-%M-%S.mp4"))
        self._status("Saving replay…")

        def work():
            try:
                engine.save_replay(self.ff, os.path.join(config.runtime_dir(), "replay"), s.replay_seconds, out)
                upload = out
                if s.vertical_clips:
                    self._status("Making vertical Shorts copy…")
                    upload = engine.make_vertical_clip(self.ff, out, out.replace(".mp4", "_vertical.mp4"),
                                                       s.vertical_mode, s.vertical_crop_x_pct, s.vertical_encoder)
                self._status(f"Clip saved: {os.path.basename(out)}")
                if s.yt_upload_clips and s.yt_token:
                    self.root.after(0, lambda: self.uploads.add(upload, "short" if upload != out else "main"))
            except Exception as e:
                self._status(f"Replay save failed: {e}")
        threading.Thread(target=work, daemon=True).start()

    # ================================================================== audio
    def _on_meter(self, name, peak, rms):
        self.meters[name] = (peak, rms, time.time())

    def _volume_changed(self, name):
        self._debounce("vol_" + name, 120, lambda: self._send_volume(name))

    def _send_volume(self, name):
        self._collect()
        sess = self.session
        if sess and sess.alive and name in sess.build.audio_srcs:
            muted = self.s.mic_muted if name == "mic" else self.s.desktop_muted
            vol = 0 if muted else (self.s.mic_volume if name == "mic" else self.s.desktop_volume)
            sess.send(f"volume@v_{name}", "volume", f"{vol / 100:.2f}")
        self._debounce("save", 800, self.save)

    def toggle_mute(self, name):
        if name == "mic":
            self.s.mic_muted = not self.s.mic_muted
        else:
            self.s.desktop_muted = not self.s.desktop_muted
        self._update_mute_buttons()
        self._send_volume(name)

    def _update_mute_buttons(self):
        for n, muted in (("mic", self.s.mic_muted), ("desktop", self.s.desktop_muted)):
            self.mute_btns[n].configure(text="🔇" if muted else "🔊", bg=RED if muted else PANEL2)

    def _draw_meters(self):
        now = time.time()
        for name, cv in self.meter_cv.items():
            w = max(10, cv.winfo_width())
            cv.delete("all")
            peak, rms, t = self.meters.get(name, (-120, -120, 0))
            if now - t > 0.6:
                peak = rms = -120
            frac = lambda db: max(0.0, min(1.0, (db + 60) / 60))
            cv.create_rectangle(0, 0, w, 8, fill=PANEL2, width=0)
            x = int(w * frac(rms))
            for x0, x1, col in ((0, min(x, int(w * 0.7)), GREEN), (int(w * 0.7), min(x, int(w * 0.9)), AMBER),
                                (int(w * 0.9), x, RED)):
                if x1 > x0:
                    cv.create_rectangle(x0, 0, x1, 8, fill=col, width=0)
            px = int(w * frac(peak))
            if px > 1:
                cv.create_line(px, 0, px, 8, fill="white")

    # ================================================================== destinations
    def _on_dest_status(self, name, state, info, kbps):
        self.dest_status[name] = (state, info, kbps)
        self.root.after(0, lambda: self._debounce("tree", 200, self._refresh_tree))

    def _refresh_tree(self):
        sel = self.tree.selection()
        self.tree.delete(*self.tree.get_children())
        for i, d in enumerate(self.s.destinations):
            if not d.enabled:
                st, info, tag = "○", "off", "disabled"
            elif d.name in self.dest_status and self.relay:
                state, err, kbps = self.dest_status[d.name]
                st, tag = "●", state
                info = {"live": f"live · {kbps:.0f} kbps", "connecting": "connecting…",
                        "reconnecting": "reconnecting…", "error": "error", "off": "off"}.get(state, state)
                if err and state != "live":
                    info += f" – {err[:40]}"
            else:
                st, info, tag = "●", f"ready · {d.platform}", "off"
            self.tree.insert("", "end", iid=str(i), values=(st, d.name, info), tags=(tag,))
        if sel and self.tree.exists(sel[0]):
            self.tree.selection_set(sel[0])

    def _selected(self):
        sel = self.tree.selection()
        return int(sel[0]) if sel else None

    def _dests_changed(self):
        self._refresh_tree()
        self.save()
        if self.relay:
            self.relay.set_destinations(self.s.destinations)

    def _add_dest(self):
        d = dialogs.DestinationDialog(self.root, Destination(), app=self).run()
        if d:
            self.s.destinations.append(d)
            self._dests_changed()

    def _edit_dest(self):
        i = self._selected()
        if i is not None:
            d = dialogs.DestinationDialog(self.root, copy.deepcopy(self.s.destinations[i]), app=self).run()
            if d:
                self.s.destinations[i] = d
                self._dests_changed()

    def _toggle_dest(self):
        i = self._selected()
        if i is not None:
            self.s.destinations[i].enabled = not self.s.destinations[i].enabled
            self._dests_changed()
            self.tree.selection_set(str(i))

    def _remove_dest(self):
        i = self._selected()
        if i is not None and messagebox.askyesno("Remove", f"Remove “{self.s.destinations[i].name}”?"):
            del self.s.destinations[i]
            self._dests_changed()

    def speed_test(self):
        from . import net
        dlg = dialogs.ProgressDialog(self.root, "Upload speed test")
        dlg.set(0, "Measuring your upload speed…")
        n = max(1, len([d for d in self.s.destinations if d.enabled]))
        need = net.required_mbps(self.s.stream_bitrate_kbps, self.s.stream_audio_kbps, n)

        def work():
            try:
                mbps = net.upload_mbps(progress=lambda p: self.root.after(0, lambda: dlg.set(p)))
                self.s.last_upload_mbps = mbps
                ok = mbps >= need
                msg = (f"Upload: {mbps:.1f} Mbps\nNeeded for {n} destination(s) at {self.s.stream_bitrate_kbps} kbps "
                       f"(+30% headroom): {need:.1f} Mbps\n\n" +
                       ("✓ You're good to go." if ok else
                        f"✗ Not enough. Lower the bitrate to about "
                        f"{int(mbps / 1.3 / n * 1000 - self.s.stream_audio_kbps)} kbps or use fewer destinations."))
            except Exception as e:
                msg, ok = f"The test couldn't run: {e}", True
            self.root.after(0, lambda: (dlg.destroy(), (messagebox.showinfo if ok else messagebox.showwarning)(
                "Upload speed test", msg)))
        threading.Thread(target=work, daemon=True).start()

    # ================================================================== texts


    def _update_clock_files(self):
        sess = self.session
        if not (sess and sess.alive):
            return
        now = time.strftime("%H:%M:%S")
        clocks = {x.id for sc in self.s.scenes for x in sc.sources if x.kind == "clock"}
        for sid, path in sess.build.text_files.items():
            if sid in clocks:
                try:
                    write_atomic(path, now)
                except OSError:
                    pass

    # ================================================================== preview + layout editor
    def _preview_rect(self):
        cw, ch = max(10, self.pv.winfo_width()), max(10, self.pv.winfo_height())
        if self._photo is not None:
            pw, ph = self._photo.width(), self._photo.height()
        else:
            pw = min(cw - 20, int((ch - 20) * 16 / 9))
            ph = int(pw * 9 / 16)
        return (cw - pw) // 2, (ch - ph) // 2, pw, ph

    def _layout_preview(self):
        ox, oy, pw, ph = self._preview_rect()
        self.pv.coords(self.pv_img, ox, oy)
        self.pv.coords(self.pv_text, self.pv.winfo_width() // 2, self.pv.winfo_height() // 2)
        self._draw_layout_boxes()

    def toggle_layout(self):
        self.edit_layout = not self.edit_layout
        self.btn_layout.configure(text="✓ Done" if self.edit_layout else "✥ Edit layout")
        if self.edit_layout:
            self._status("Drag sources on the preview to move them · mouse wheel to resize")
        self._draw_layout_boxes()

    def _src_by_id(self, sid):
        return next((x for x in self._scene().sources if x.id == sid), None)

    def _src_box(self, src):
        """(x, y, w, h) in % of the canvas, as drawn."""
        if src.kind in ("text", "clock"):
            txt = "00:00:00" if src.kind == "clock" else src.text
            fs, pad, tw, th = engine.text_layer_size(src, txt, 1920, 1080)
            w, h = tw / 19.2, th / 10.8
            if src.centered:
                return (100 - w) / 2, (100 - h) / 2, w, h
            return src.x_pct, src.y_pct, w, h
        return src.x_pct, src.y_pct, src.w_pct, src.h_pct

    def _layout_items(self):
        return [(x.id, x.name, *self._src_box(x)) for x in self._scene().sources if x.visible]

    def _draw_layout_boxes(self):
        self.pv.delete("layout")
        if not self.edit_layout:
            return
        ox, oy, pw, ph = self._preview_rect()
        if self._photo is None:
            self.pv.create_rectangle(ox, oy, ox + pw, oy + ph, outline=PANEL3, dash=(4, 4), tags="layout")
        for key, label, x, y, w, h in self._layout_items():
            x0, y0 = ox + pw * x / 100, oy + ph * y / 100
            x1, y1 = x0 + pw * w / 100, y0 + ph * h / 100
            self.pv.create_rectangle(x0, y0, x1, y1, outline=ACCENT, width=2, fill="", tags=("layout", f"item:{key}"))
            self.pv.create_rectangle(x0, y0, x1, y1, outline="", fill=ACCENT, stipple="gray12",
                                     tags=("layout", f"item:{key}"))
            self.pv.create_text(x0 + 4, y0 + 2, anchor="nw", text=label, fill="white", font=FONT_SMALL,
                                tags=("layout", f"item:{key}"))

    def _item_at(self, x, y):
        for cid in reversed(self.pv.find_overlapping(x, y, x, y)):
            for tag in self.pv.gettags(cid):
                if tag.startswith("item:"):
                    return tag[5:]
        return None

    def _get_pos(self, key):
        src = self._src_by_id(key)
        x, y, w, h = self._src_box(src)
        return x, y

    def _set_pos(self, key, x, y):
        src = self._src_by_id(key)
        if src:
            src.centered = False
            src.x_pct, src.y_pct = max(-50.0, min(99.0, x)), max(-50.0, min(99.0, y))

    def _drag_start(self, e):
        if not self.edit_layout:
            return
        key = self._item_at(e.x, e.y)
        if key:
            self.drag = (key, e.x, e.y, *self._get_pos(key))

    def _drag_move(self, e):
        if not self.drag:
            return
        key, sx, sy, px, py = self.drag
        _, _, pw, ph = self._preview_rect()
        self._set_pos(key, px + (e.x - sx) / pw * 100, py + (e.y - sy) / ph * 100)
        self._draw_layout_boxes()
        self._debounce("live_move", 60, lambda k=key: self._send_position(k))

    def _drag_end(self, e):
        if self.drag:
            self._send_position(self.drag[0])
            self.drag = None
            self._debounce("save", 500, self.save)

    def _send_position(self, key):
        sess = self.session
        k = self.s.active_scene
        src = self._src_by_id(key)
        if src and sess and sess.alive and (k, key) in sess.build.overlays and k in sess.build.live_scenes:
            W, H, _ = sess.build.canvas
            bw, bh = sess.build.overlays[(k, key)]
            x, y = engine.overlay_pos(src, W, H, bw, bh)
            sess.send(f"overlay@o{k}_{key}", "x", x)
            sess.send(f"overlay@o{k}_{key}", "y", y)
        elif sess and sess.alive:
            self._scene_changed()

    def _wheel(self, e, delta=None):
        if not self.edit_layout:
            return
        key = self._item_at(e.x, e.y)
        src = self._src_by_id(key) if key else None
        if not src:
            return
        up = (delta or e.delta) > 0
        if src.kind in ("text", "clock"):
            src.size_pct = max(1, min(30, src.size_pct + (0.5 if up else -0.5)))
        else:
            f = 1.05 if up else 1 / 1.05
            if 2 <= src.w_pct * f <= 200:
                src.w_pct *= f
                src.h_pct *= f
        self._draw_layout_boxes()
        self._scene_changed()

    def _preview_loop(self):
        sess = self.session
        showing = sess and sess.alive and "preview" in sess.outputs
        if showing and sess.frame_id != self._shown_frame and sess.latest_frame:
            frame = sess.latest_frame
            self._shown_frame = sess.frame_id
            first = self._photo is None
            try:
                photo = tk.PhotoImage(data=frame, format="PPM")
            except tk.TclError:
                photo = tk.PhotoImage(data=base64.b64encode(frame), format="PPM")
            self.pv.itemconfigure(self.pv_img, image=photo)
            self.pv.itemconfigure(self.pv_text, text="")
            self._photo = photo
            if first:
                self._layout_preview()
        elif not showing and self._photo is not None:
            self._photo = None
            self.pv.itemconfigure(self.pv_img, image="")
            self.pv.itemconfigure(self.pv_text, text="Preview is off\n\nF8 preview · F9 record · F10 go live")
            self._layout_preview()
        self.root.after(max(40, 1000 // max(1, self.s.preview_fps)), self._preview_loop)

    # ================================================================== periodic
    def _refresh_buttons(self):
        st = "disabled" if self.busy else "normal"
        w = self.want
        self.btn_stream.configure(text="Stop Streaming" if w["stream"] else "Start Streaming",
                                  bg=RED if w["stream"] else ACCENT, activebackground=RED if w["stream"] else ACCENT, state=st)
        self.btn_rec.configure(text="Stop Recording" if w["record"] else "Start Recording",
                               bg=RED if w["record"] else PANEL3, activebackground=RED if w["record"] else PANEL3, state=st)
        self.btn_replay.configure(text="Stop Replay Buffer" if w["replay"] else "Start Replay Buffer",
                                  bg="#6b4fd8" if w["replay"] else PANEL3, state=st)
        self.btn_save.configure(state="normal" if w["replay"] and not self.busy else "disabled")
        self.btn_prev.configure(text="Stop Preview" if w["preview"] else "Start Preview", state=st)

    def _tick(self):
        now = time.time()
        sess = self.session
        alive = sess is not None and sess.alive
        live = alive and "stream" in sess.outputs
        rec = alive and "record" in sess.outputs
        rep = alive and "replay" in sess.outputs
        self.lbl_live.configure(text=f"LIVE {fmt_dur(now - self.live_started) if live and self.live_started else '00:00:00'}",
                                foreground=RED if live else MUTED)
        self.lbl_rec.configure(text=f"REC {fmt_dur(now - self.rec_started) if rec and self.rec_started else '00:00:00'}",
                               foreground=RED if rec else MUTED)
        for lbl, on in ((self.b_live, live), (self.b_rec, rec), (self.b_replay, rep)):
            if on:
                lbl.pack(side="left", padx=(0, 4))
            else:
                lbl.pack_forget()
        scn = self.s.scenes[self.s.active_scene].name if self.s.scenes else ""
        self.b_scene.configure(text=f"Scene: {scn}")
        if alive:
            self.b_scene.pack(side="left")
        else:
            self.b_scene.pack_forget()
        st = self.last_stats
        if alive and st and (live or rec or rep):
            speed = st.get("rspeed")
            warn = "  ⚠ PC can't keep up – lower resolution/FPS" if speed is not None and speed < 0.95 else ""
            shown = f"{speed:.2f}x" if speed is not None else "…"
            self.lbl_perf.configure(text=f"FPS {st['fps']:.0f}   Speed {shown}   Dropped {st['drop']}{warn}",
                                    foreground=AMBER if warn else MUTED)
        else:
            self.lbl_perf.configure(text="")
        self._draw_meters()
        if int(now * 2) % 2 == 0:
            self._watchdog(now)
        if self.fix_banner_until and now > self.fix_banner_until:
            self.fix_banner_until = 0
            self.lbl_fix.configure(text="")
        if int(now * 2) % 2 == 0:
            self._update_clock_files()
        if int(now) % 5 == 0:
            self._check_disk(rec)
        if int(now) % 15 == 0:
            self._check_schedules()
            self._poll_segment_lists()
        if int(now) % 3 == 0:
            self._update_tray()
        self.root.after(500, self._tick)

    def _check_disk(self, recording):
        folder = self.s.rec_folder
        try:
            os.makedirs(folder, exist_ok=True)
            free = shutil.disk_usage(folder).free
        except OSError:
            return
        mbps = self.s.rec_bitrate_mbps + (self.s.vertical_bitrate_kbps / 1000 if self.s.vertical_enabled else 0)
        secs_left = free * 8 / (mbps * 1e6) if mbps else 0
        self.lbl_disk.configure(text=f"Disk {free / 1e9:.0f} GB free · ~{fmt_dur(secs_left)[:-3]} h:m of recording",
                                foreground=RED if secs_left < self.s.disk_warn_minutes * 60 else MUTED)
        if recording and free < 2e9:
            self.want["record"] = False
            self.apply()
            messagebox.showwarning("Disk full", "Less than 2 GB left – recording was stopped to protect your file.")
        elif recording and secs_left < self.s.disk_warn_minutes * 60 and not self.disk_warned:
            self.disk_warned = True
            self.root.after(0, lambda: messagebox.showwarning(
                "Low disk space", f"Only about {int(secs_left // 60)} minutes of recording space left on this drive."))
        elif secs_left > self.s.disk_warn_minutes * 120:
            self.disk_warned = False

    def _poll_segment_lists(self):
        sess = self.session
        if sess and sess.alive and sess.build.seg_lists:
            for kind, lst, folder in sess.build.seg_lists:
                for k, p in self._read_seg_list(kind, lst, folder):
                    self._file_done(k, p)

    def _check_schedules(self):
        now = time.localtime()
        today = now.tm_wday
        minutes = now.tm_hour * 60 + now.tm_min
        for i, sc in enumerate(self.s.schedules):
            if not sc.enabled:
                continue
            try:
                hh, mm = [int(x) for x in sc.start.split(":")]
            except ValueError:
                continue
            start = hh * 60 + mm
            occ = f"{i}|{time.strftime('%Y-%m-%d')}|{sc.start}"
            outputs = {"record": ["record"], "stream": ["stream"], "both": ["record", "stream"]}[sc.action]
            if today in sc.days and start <= minutes < start + sc.duration_min and occ not in self.sched_done:
                self.sched_done.add(occ)
                if any(self.want[o] for o in outputs):
                    continue
                if sc.profile and not any(self.want.values()):
                    try:
                        self.load_profile(sc.profile, quiet=True)
                    except Exception as e:
                        self._log(f"[schedule] profile: {e}")
                for o in outputs:
                    self.want[o] = True
                self.sched_started[occ] = (outputs, time.time() + sc.duration_min * 60 - (minutes - start) * 60)
                self._status(f"Schedule “{sc.name}” started")
                self.apply()
        for occ, (outputs, end) in list(self.sched_started.items()):
            if time.time() >= end:
                del self.sched_started[occ]
                for o in outputs:
                    self.want[o] = False
                self._status("Scheduled session finished")
                self.apply()

    # ================================================================== tray / hotkeys
    def _poll_events(self):
        if self.tray:
            while not self.tray.events.empty():
                ev = self.tray.events.get_nowait()
                self._handle_event(ev)
        self.root.after(100, self._poll_events)

    def _handle_event(self, ev):
        if ev == "show" or ev == "menu:show":
            self.root.deiconify()
            self.root.lift()
            self.root.focus_force()
        elif ev.startswith("menu:") or ev.startswith("hotkey:"):
            act = ev.split(":", 1)[1]
            {"stream": self.toggle_stream, "record": self.toggle_record, "replay_buffer": self.toggle_replay,
             "save_replay": self.save_replay, "quit": self.on_close,
             "scene_next": lambda: self.switch_scene((self.s.active_scene + 1) % len(self.s.scenes)),
             "scene_prev": lambda: self.switch_scene((self.s.active_scene - 1) % len(self.s.scenes)),
             "mute_mic": lambda: self.toggle_mute("mic")}.get(act, lambda: None)()
        elif ev.startswith("hotkeys_failed:"):
            self._status("Some hotkeys are taken by other apps: " + ev.split(":", 1)[1])
        elif ev.startswith("error:"):
            self._log("[tray] " + ev)

    def _on_unmap(self, e):
        if e.widget is self.root and self.s.minimize_to_tray and self.tray and self.tray.hwnd \
                and self.root.state() == "iconic":
            self.root.after(10, self.root.withdraw)

    def _update_tray(self):
        if not self.tray:
            return
        parts = ["CastForge"]
        if self.want["stream"] and self.live_started:
            parts.append(f"LIVE {fmt_dur(time.time() - self.live_started)}")
        if self.want["record"]:
            parts.append("REC")
        if self.want["replay"]:
            parts.append("Replay")
        self.tray.set_tooltip(" · ".join(parts))

    # ================================================================== profiles
    def save_profile(self):
        name = simpledialog.askstring("Save profile", "Profile name (e.g. “GTA 1080p60 + 4K record”):", parent=self.root)
        if name:
            self._collect()
            config.save_profile(name, self.s)
            self._status(f"Profile “{name}” saved")

    def load_profile(self, name, quiet=False):
        if any(self.want[k] for k in ("record", "stream", "replay")):
            if not quiet:
                messagebox.showinfo("Profiles", "Stop streaming/recording before switching profiles.")
            return
        self.s = config.apply_profile(name, self.s)
        config.save(self.s)
        self._load_into_ui()
        self._status(f"Profile “{name}” loaded")
        if self.want["preview"]:
            self.apply(force=True)

    def delete_profile(self, name):
        if messagebox.askyesno("Delete profile", f"Delete profile “{name}”?"):
            config.delete_profile(name)

    # ================================================================== updates
    def check_updates(self, manual):
        src = self.s.update_source
        if not src:
            if manual:
                messagebox.showinfo("Updates", "No update source is set, so use “Install update from file…” to pick a "
                                               "new CastForge-Setup-x.y.z.exe, or set a source in Settings → Updates.")
            return

        def work():
            try:
                info = updater.check(src)
            except Exception as e:
                if manual:
                    self.root.after(0, lambda: messagebox.showerror("Updates", f"Couldn't check for updates:\n{e}"))
                return
            if info and updater.is_newer(info["version"]):
                self.root.after(0, lambda: self._offer_update(info))
            elif manual:
                self.root.after(0, lambda: messagebox.showinfo("Updates", f"You have the latest version ({__version__})."))
        threading.Thread(target=work, daemon=True).start()

    def _offer_update(self, info):
        notes = (info.get("notes") or "").strip()
        if not messagebox.askyesno("Update available",
                                   f"CastForge {info['version']} is available (you have {__version__}).\n\n"
                                   f"{notes[:600]}\n\nDownload and install it now?"):
            return
        if info.get("path"):
            self._install(info["path"], info.get("sha256", ""))
            return
        dest = os.path.join(tempfile.gettempdir(), f"CastForge-Setup-{info['version']}.exe")
        dlg = dialogs.ProgressDialog(self.root, "Downloading update")

        def work():
            try:
                updater.download(info["url"], dest, lambda d, t: self.root.after(
                    0, lambda: dlg.set(100 * d / t if t else 0, f"{d / 1e6:.0f} MB")))
                updater.verify(dest, info.get("sha256", ""))
                self.root.after(0, lambda: (dlg.destroy(), self._install(dest, "")))
            except Exception as e:
                self.root.after(0, lambda: (dlg.destroy(), messagebox.showerror("Update", str(e))))
        threading.Thread(target=work, daemon=True).start()

    def _check_pending_update(self):
        """After an update attempt: confirm success, or explain what to do if it didn't install."""
        want, path = self.s.pending_update, self.s.pending_update_file
        if not want:
            return
        self.s.pending_update = self.s.pending_update_file = ""
        self.save()
        if want == "new" or not updater.is_newer(want):
            self._note_fix(f"Updated to version {__version__}")
            return
        log = updater.update_log_path()
        detail = ""
        try:
            with open(log, encoding="utf-8", errors="replace") as fh:
                lines = [l.strip() for l in fh if l.strip()]
            errs = [l for l in lines if any(k in l.lower() for k in ("error", "abort", "denied", "failed"))]
            detail = "\n\nInstaller log says:\n" + "\n".join((errs or lines)[-4:])[-600:]
        except OSError:
            detail = "\n\n(The installer didn't start – Windows may have blocked it.)"
        if messagebox.askyesno(
                "Update didn't finish",
                f"The update to {want} didn't install (you still have {__version__}).{detail}\n\n"
                "Open the installer now? Close CastForge first, then double-click it and click Yes if Windows "
                "asks for permission."):
            if path and os.path.isfile(path):
                subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])

    def install_update_from_file(self):
        p = filedialog.askopenfilename(title="Choose the new CastForge-Setup-x.y.z.exe",
                                       filetypes=[("CastForge installer", "*.exe"), ("All files", "*.*")])
        if not p:
            return
        if not updater.looks_like_installer(p):
            messagebox.showerror("Update", "That file isn't a Windows installer.")
            return
        v = updater.version_from_filename(p)
        if v and not updater.is_newer(v) and not messagebox.askyesno(
                "Update", f"That installer is version {v} and you already have {__version__}. Install it anyway?"):
            return
        self._install(p, "")

    def _install(self, path, sha):
        if any(self.want[k] for k in ("record", "stream")):
            messagebox.showinfo("Update", "Stop streaming and recording first, then install the update.")
            return
        try:
            updater.verify(path, sha)
        except ValueError as e:
            messagebox.showerror("Update", str(e))
            return
        admin = updater.installed_for_all_users()
        if not messagebox.askyesno(
                "Install update",
                "CastForge will close and the installer will appear in a few seconds.\n\n" +
                ("Windows will ask “Do you want to allow this app to make changes?” – click Yes "
                 "(CastForge is installed for all users, so updating needs permission).\n\n" if admin else "") +
                "CastForge starts again when the update is finished. Continue?"):
            return
        self.s.pending_update = updater.version_from_filename(path) or "new"
        self.s.pending_update_file = path
        self.save()
        if self.session:
            self.session.stop()
        if self.relay:
            self.relay.close()
        try:
            updater.launch_installer(path)
        except Exception as e:
            messagebox.showerror("Update", str(e))
            return
        self._quit()

    # ================================================================== misc
    def on_settings_saved(self, ffmpeg_changed=False):
        self.save()
        if self.tray:
            self.tray.set_hotkeys(self.s.hotkeys)
        if ffmpeg_changed:
            self.ff = engine.find_ffmpeg(self.s.ffmpeg_path)
            self.encoders = {}
            threading.Thread(target=self._startup_probe, daemon=True).start()
        self._scene_changed()
        self._status("Settings saved")

    def _on_stats(self, d):
        self.last_stats = d

    def _log(self, line):
        self.log_lines.append(line)

    def _status(self, msg):
        try:
            self.root.after(0, lambda: self.status_msg.set(msg))
        except RuntimeError:
            pass



    def open_rec_folder(self):
        folder = self.s.rec_folder
        os.makedirs(folder, exist_ok=True)
        if sys.platform.startswith("win"):
            os.startfile(folder)
        else:
            subprocess.Popen(["xdg-open", folder])

    def open_chat(self):
        if self.chat_win is not None and self.chat_win.winfo_exists():
            self.chat_win.lift()
        else:
            self.chat_win = dialogs.ChatWindow(self)

    def open_log(self):
        w = tk.Toplevel(self.root)
        w.title("FFmpeg log")
        w.configure(bg=BG)
        w.geometry("960x520")
        t = tk.Text(w, bg=PANEL2, fg=FG, insertbackground=FG, font=("Consolas", 9), wrap="word")
        t.pack(fill="both", expand=True)

        def fill():
            t.delete("1.0", "end")
            t.insert("end", "\n".join(self.log_lines) or "(empty)")
            t.see("end")
        bar = ttk.Frame(w)
        bar.pack(fill="x")
        ttk.Button(bar, text="Refresh", command=fill).pack(side="left", padx=6, pady=6)
        ttk.Button(bar, text="Copy all", command=lambda: (self.root.clipboard_clear(),
                                                          self.root.clipboard_append(t.get("1.0", "end")))).pack(side="left")
        fill()

    def _ffmpeg_missing(self):
        messagebox.showwarning(
            "FFmpeg needed",
            "CastForge uses FFmpeg for capture and encoding, and it wasn't found.\n\n"
            "• Reinstall CastForge (the installer includes FFmpeg), or\n"
            "• run install_ffmpeg.bat, or set its path in Settings → General.")

    def on_close(self):
        if any(self.want[k] for k in ("record", "stream")) and not messagebox.askyesno(
                "Quit", "You're still recording or live. Stop everything and quit?"):
            return
        self.save()
        self._status("Finishing files…")
        self.root.update_idletasks()
        if self.session:
            self.session.stop()
            self._files_finished(self.session)
        if self.relay:
            self.relay.close()
        pending = [j for j in self.uploads.jobs if j.status in ("queued", "uploading")]
        if pending and not messagebox.askyesno("Uploads", f"{len(pending)} upload(s) still running. Quit anyway?"):
            return
        self._quit()

    def _quit(self):
        if self.chat_win is not None:
            try:
                self.chat_win.close()
            except Exception:
                pass
        if self.tray:
            self.tray.close()
        self.root.destroy()


def main():
    platform_win.enable_dpi_awareness()
    if not platform_win.acquire_single_instance():
        r = tk.Tk()
        r.withdraw()
        messagebox.showinfo(config.APP_NAME, "CastForge Studio is already running (check the system tray).")
        r.destroy()
        return
    root = tk.Tk()
    try:
        root.tk.call("tk", "scaling", root.winfo_fpixels("1i") / 72.0)
    except tk.TclError:
        pass
    App(root)
    root.mainloop()
