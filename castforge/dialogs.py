"""Dialogs and tool windows for CastForge Studio."""
from __future__ import annotations

import copy
import os
import threading
import time
import tkinter as tk
import webbrowser
from tkinter import colorchooser, filedialog, messagebox, simpledialog, ttk

from . import __version__, config, engine, platform_win
from .engine import (Destination, PLATFORM_PRESETS, RECORD_ENCODERS, RESOLUTIONS, STREAM_ENCODERS,
                     HW_SUFFIXES, Schedule, Source, SOURCE_KINDS, VERTICAL_MODES, DEFAULT_HOTKEYS)
from .theme import ACCENT, BG, FG, FONT_B, GREEN, MUTED, PANEL, PANEL2, RED, AMBER

DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
HOTKEY_LABELS = {"record": "Start/stop recording", "stream": "Start/stop streaming",
                 "replay_buffer": "Start/stop replay buffer", "save_replay": "Save replay clip",
                 "scene_next": "Next scene", "scene_prev": "Previous scene", "mute_mic": "Mute/unmute mic"}


def enc_label(name: str, info) -> str:
    kind = "GPU" if name.endswith(HW_SUFFIXES) else "CPU"
    if info is None:
        return f"{name}  ({kind})"
    if not info.get("ok"):
        return f"{name}  ({kind}, not working on this PC)"
    return f"{name}  ({kind}{', 8K ✓' if info.get('8k') else ''})"


class Form:
    """Small helper for label/field grids."""

    def __init__(self, parent):
        self.p = parent
        self.row = 0
        parent.columnconfigure(1, weight=1)

    def _label(self, text):
        ttk.Label(self.p, text=text).grid(row=self.row, column=0, sticky="w", pady=4, padx=(0, 10))

    def combo(self, text, value, values, readonly=True, width=None):
        self._label(text)
        v = tk.StringVar(value=value)
        cb = ttk.Combobox(self.p, textvariable=v, values=values, state="readonly" if readonly else "normal")
        if width:
            cb.configure(width=width)
        cb.grid(row=self.row, column=1, columnspan=2, sticky="ew")
        self.last = cb
        self.row += 1
        return v

    def spin(self, text, value, lo, hi, inc=1):
        self._label(text)
        v = tk.StringVar(value=str(value))
        ttk.Spinbox(self.p, from_=lo, to=hi, increment=inc, textvariable=v).grid(row=self.row, column=1,
                                                                                columnspan=2, sticky="ew")
        self.row += 1
        return v

    def entry(self, text, value, show=None):
        self._label(text)
        v = tk.StringVar(value=value)
        e = ttk.Entry(self.p, textvariable=v, show=show or "")
        e.grid(row=self.row, column=1, columnspan=2, sticky="ew")
        self.row += 1
        return v, e

    def path(self, text, value, folder=False, types=None):
        self._label(text)
        v = tk.StringVar(value=value)
        ttk.Entry(self.p, textvariable=v).grid(row=self.row, column=1, sticky="ew")

        def browse():
            p = (filedialog.askdirectory(initialdir=v.get() or None, parent=self.p) if folder
                 else filedialog.askopenfilename(parent=self.p, filetypes=types or [("All", "*.*")]))
            if p:
                v.set(p)
        ttk.Button(self.p, text="…", width=3, command=browse).grid(row=self.row, column=2, padx=(4, 0))
        self.row += 1
        return v

    def check(self, text, value):
        v = tk.BooleanVar(value=value)
        ttk.Checkbutton(self.p, text=text, variable=v).grid(row=self.row, column=1, columnspan=2, sticky="w", pady=2)
        self.row += 1
        return v

    def note(self, text, wrap=560):
        ttk.Label(self.p, text=text, style="Muted.TLabel", wraplength=wrap, justify="left").grid(
            row=self.row, column=0, columnspan=3, sticky="w", pady=(6, 2))
        self.row += 1

    def button(self, text, cmd, col=1):
        b = ttk.Button(self.p, text=text, command=cmd)
        b.grid(row=self.row, column=col, sticky="w", pady=4)
        self.row += 1
        return b


class Modal(tk.Toplevel):
    def __init__(self, parent, title, size=None):
        super().__init__(parent)
        self.title(title)
        self.configure(bg=PANEL)
        self.transient(parent)
        if size:
            self.geometry(size)
        self.result = None
        self.body = ttk.Frame(self, padding=14, style="Panel.TFrame")
        self.body.pack(fill="both", expand=True)

    def buttons(self, ok_text="OK"):
        bar = ttk.Frame(self, style="Panel.TFrame", padding=(14, 0, 14, 12))
        bar.pack(fill="x", side="bottom", before=self.body)   # always visible, even in a small window
        ttk.Button(bar, text="Cancel", command=self.destroy).pack(side="right")
        ttk.Button(bar, text=ok_text, command=self.ok).pack(side="right", padx=6)
        self.bind("<Return>", lambda e: self.ok())
        self.bind("<Escape>", lambda e: self.destroy())

    def run(self):
        self.grab_set()
        self.wait_window()
        return self.result

    def ok(self):
        self.destroy()


# ====================================================================== small editors
class DestinationDialog(Modal):
    HINTS = {
        "YouTube": "YouTube Studio → Go live → Stream → copy the Stream key.",
        "Twitch": "Twitch Creator Dashboard → Settings → Stream → Primary Stream key.",
        "Facebook Live": "Facebook Live Producer → Streaming software → copy the Stream key.",
        "Kick": "Kick dashboard → Settings → Stream URL & Key. Paste both (URL starts with rtmps://).",
        "TikTok": "TikTok LIVE Producer gives a Server URL and Stream key (account needs LIVE access).",
        "X (Twitter)": "Media Studio → Producer → create a source; paste its RTMP URL and key.",
    }

    CONNECTABLE = {"YouTube": "youtube", "Twitch": "twitch", "Kick": "kick"}

    def __init__(self, parent, dest: Destination, app=None):
        super().__init__(parent, "Stream destination")
        self.app, self.account = app, dest.account
        f = Form(self.body)
        self.v_platform = f.combo("Platform", dest.platform, list(PLATFORM_PRESETS))
        self.v_name, _ = f.entry("Name", dest.name)
        self.v_server, _ = f.entry("Server URL", dest.server)
        self.v_key, self.e_key = f.entry("Stream key", dest.key, show="•")
        self.v_show = tk.BooleanVar()
        ttk.Checkbutton(self.body, text="Show key", variable=self.v_show,
                        command=lambda: self.e_key.configure(show="" if self.v_show.get() else "•")
                        ).grid(row=f.row, column=1, sticky="w")
        f.row += 1
        self.v_on = f.check("Enabled", dest.enabled)
        acc = ttk.Frame(self.body, style="Panel.TFrame")
        acc.grid(row=f.row, column=0, columnspan=3, sticky="ew", pady=(8, 0))
        self.btn_connect = ttk.Button(acc, text="🔗 Connect account (fills in URL + key)", command=self._connect)
        self.btn_connect.pack(side="left")
        self.acc_status = ttk.Label(acc, style="Muted.TLabel",
                                    text=f"Linked to your {dest.account.title()} account" if dest.account else "")
        self.acc_status.pack(side="left", padx=8)
        f.row += 1
        self.hint = ttk.Label(self.body, style="Muted.TLabel", wraplength=420, justify="left")
        self.hint.grid(row=f.row, column=0, columnspan=3, sticky="w", pady=(8, 0))
        self.v_platform.trace_add("write", lambda *a: self._preset())
        self._update_hint()
        self.buttons()

    def _connect(self):
        plat = self.CONNECTABLE.get(self.v_platform.get())
        if not plat or not self.app:
            messagebox.showinfo("Connect account", "Facebook, TikTok and X don't let apps fetch your stream key – "
                                "copy the key from their live dashboard and paste it here.", parent=self)
            return
        self.btn_connect.configure(state="disabled")
        self.acc_status.configure(text="Signing in – finish it in your browser…")

        def show_code(code):
            self.after(0, lambda: messagebox.showinfo(
                "Twitch sign-in", f"Twitch has opened in your browser.\n\nIf it asks for a code, enter:\n\n{code}\n\n"
                                  "Then click Authorize. This window can be closed.", parent=self))

        def work():
            try:
                server, key, name = self.app.fetch_account_key(plat, interactive=True, on_code=show_code)
                def ok():
                    self.v_server.set(server)
                    self.v_key.set(key)
                    if not self.v_name.get() or self.v_name.get() in PLATFORM_PRESETS:
                        self.v_name.set(f"{self.v_platform.get()} ({name})")
                    self.account = plat
                    self.acc_status.configure(text=f"✓ Connected as {name} – key filled in")
                    self.btn_connect.configure(state="normal")
                self.after(0, ok)
            except Exception as e:
                def bad(e=e):
                    self.acc_status.configure(text="")
                    self.btn_connect.configure(state="normal")
                    messagebox.showerror("Connect account", str(e), parent=self)
                self.after(0, bad)
        threading.Thread(target=work, daemon=True).start()

    def _preset(self):
        p = self.v_platform.get()
        self.account = ""
        self.v_server.set(PLATFORM_PRESETS.get(p, ""))
        if not self.v_name.get() or self.v_name.get() in PLATFORM_PRESETS:
            self.v_name.set(p)
        self._update_hint()

    def _update_hint(self):
        self.hint.configure(text=self.HINTS.get(self.v_platform.get(), "Paste any RTMP/RTMPS server URL and key."))

    def ok(self):
        if not self.v_server.get().strip().lower().startswith(("rtmp://", "rtmps://", "srt://")):
            if not messagebox.askyesno("Server URL", "The server URL normally starts with rtmp:// or rtmps://. "
                                                     "Use it anyway?", parent=self):
                return
        self.result = Destination(name=self.v_name.get().strip() or self.v_platform.get(),
                                  platform=self.v_platform.get(), server=self.v_server.get().strip(),
                                  key=self.v_key.get().strip(), enabled=bool(self.v_on.get()),
                                  account=self.account if self.CONNECTABLE.get(self.v_platform.get()) == self.account
                                  else "")
        self.destroy()


class NewSceneDialog(Modal):
    TEMPLATES = ["Game capture", "Screen capture", "Webcam (Just Chatting)", "Title card (Starting Soon / BRB / Ending)",
                 "Copy of the current scene", "Empty"]

    def __init__(self, parent, name):
        super().__init__(parent, "New scene")
        f = Form(self.body)
        self.v_name, _ = f.entry("Name", name)
        self.v_tpl = f.combo("Start from", self.TEMPLATES[0], self.TEMPLATES)
        self.v_text, _ = f.entry("Title text (title cards)", "")
        f.note("Then add or remove sources for this scene in the Sources panel (+ button).", 380)
        self.buttons("Create")

    def ok(self):
        self.result = (self.v_name.get().strip() or "Scene", self.v_tpl.get(), self.v_text.get().strip())
        self.destroy()


class SourceDialog(Modal):
    PLACES = ["Keep current", "Full screen", "Top-left", "Top-right", "Bottom-left", "Bottom-right", "Centre"]

    def __init__(self, app, src: Source, new=False):
        super().__init__(app.root, ("Add " if new else "Edit ") + SOURCE_KINDS.get(src.kind, src.kind))
        self.app, self.src, self.new = app, src, new
        k = src.kind
        f = Form(self.body)
        self.v_name, _ = f.entry("Name", src.name)
        if k == "display":
            opts = app.display_options()
            self.v_disp = f.combo("Display", opts[min(src.display_index, len(opts) - 1)], opts)
            self.v_method = f.combo("Capture method", "GDI – compatible" if src.capture_method == "gdigrab"
                                    else "DXGI – fast (recommended)", ["DXGI – fast (recommended)", "GDI – compatible"])
        if k in ("game", "window"):
            cur = src.window_title + (f"  —  {src.window_exe}" if src.window_exe else "")
            self.v_target = f.combo("Game / window" if k == "game" else "Window", cur.strip(), app.window_choices(),
                                    readonly=False)
            self.cb_target = f.last
            ttk.Button(self.body, text="↻", width=3, command=self._refresh_windows).grid(row=f.row - 1, column=3, padx=4)
            if not app.windows:
                self._refresh_windows()
            f.note("Start the game first, then pick it here (↻ refreshes). Game capture keeps working when the "
                   "game is fullscreen or behind other windows.", 420)
        if k in ("display", "game", "window"):
            self.v_cursor = f.check("Capture mouse cursor", src.cursor)
        if k == "webcam":
            self.v_dev = f.combo("Device", src.device, app.video_devs, readonly=False)
            self.modes = {}
            cur = engine.mode_label(src.dev_format, src.dev_size, src.dev_fps) if src.dev_size else "Automatic"
            if src.dev_size:
                self.modes[cur] = (src.dev_format, src.dev_size, src.dev_fps)
            self.v_mode = f.combo("Mode", cur, ["Automatic"] + list(self.modes))
            self.cb_mode = f.last
            ttk.Button(self.body, text="Detect", command=self._detect_modes).grid(row=f.row - 1, column=3, padx=4)
            f.note("Automatic picks the lightest mode that matches your recording (e.g. 1080p60 when you record "
                   "1080p60). Only choose a mode yourself if Automatic doesn't work.", 420)
            if not app.video_devs:
                f.note("No video devices found yet – plug the camera in and use ↻ in the Audio Mixer panel.", 420)
        if k in ("image", "video"):
            types = ([("Images", "*.png *.jpg *.jpeg *.bmp *.gif")] if k == "image"
                     else [("Videos", "*.mp4 *.mkv *.mov *.webm *.avi")])
            self.v_path = f.path("File", src.path, types=types + [("All files", "*.*")])
            if k == "video":
                f.note("The video loops forever (its sound isn't included).", 420)
        if k == "text":
            self.v_text, _ = f.entry("Text", src.text)
        if k in ("text", "clock"):
            self.v_size = f.spin("Size (% of screen height)", src.size_pct, 1, 30, 0.5)
            self.v_color = self._color_row(f, "Text colour", src.color)
            self.v_box = f.check("Dark box behind the text", src.box)
            self.v_centered = f.check("Centre on screen", src.centered)
        if k == "color":
            self.v_color = self._color_row(f, "Colour", src.color)
        if k not in ("text", "clock"):
            default = "Full screen" if (new and k in ("display", "game", "window", "color", "test", "video")) else "Keep current"
            self.v_place = f.combo("Position", default, self.PLACES)
            self.v_w = f.spin("Width (% of screen)", round(src.w_pct, 1), 2, 100, 1)
        self.v_vis = f.check("Visible", src.visible)
        f.note("Tip: use ✥ Edit layout to drag sources on the preview, and the mouse wheel to resize.", 420)
        self.buttons("Add" if new else "OK")

    def _color_row(self, f, label, value):
        v, _ = f.entry(label, value)

        def pick():
            c = colorchooser.askcolor(v.get() if v.get().startswith("#") else None, parent=self)[1]
            if c:
                v.set(c)
        ttk.Button(self.body, text="Pick…", command=pick).grid(row=f.row - 1, column=3, padx=4)
        return v

    def _detect_modes(self):
        dev = self.v_dev.get().strip()
        if not dev or not self.app.ff:
            return
        self.v_mode.set("Detecting…")

        def work():
            modes = engine.list_dshow_modes(self.app.ff, dev)
            self.after(0, lambda: self._set_modes(modes))
        threading.Thread(target=work, daemon=True).start()

    def _set_modes(self, modes):
        if modes:
            self.app.dev_modes[self.v_dev.get().strip()] = modes
        self.modes = {engine.mode_label(*m): m for m in modes}
        self.cb_mode.configure(values=["Automatic"] + list(self.modes))
        self.v_mode.set(next(iter(self.modes), "Automatic") if modes else "Automatic")
        if not modes:
            messagebox.showinfo("Modes", "The device didn't report any modes (is another app using it?). "
                                         "Automatic will be used.", parent=self)

    def _refresh_windows(self):
        vals = self.app._refresh_windows()
        self.cb_target.configure(values=vals)

    def ok(self):
        import copy as _copy
        s = _copy.deepcopy(self.src)
        k = s.kind
        s.name = self.v_name.get().strip() or SOURCE_KINDS.get(k, k)
        s.visible = bool(self.v_vis.get())
        if k == "display":
            opts = self.app.display_options()
            s.display_index = opts.index(self.v_disp.get()) if self.v_disp.get() in opts else 0
            x, y, w, h, _ = self.app.monitors[min(s.display_index, len(self.app.monitors) - 1)]
            s.display_rect = [x, y, w, h]
            s.capture_method = "gdigrab" if self.v_method.get().startswith("GDI") else "ddagrab"
        if k in ("game", "window"):
            tgt = self.v_target.get().strip()
            if not tgt:
                messagebox.showerror("Source", "Pick the game or window to capture.", parent=self)
                return
            if "  —  " in tgt:
                s.window_title, s.window_exe = [x.strip() for x in tgt.rsplit("  —  ", 1)]
            else:
                s.window_title, s.window_exe = tgt, ""
            if k == "window":
                s.window_exe = ""
        if k in ("display", "game", "window"):
            s.cursor = bool(self.v_cursor.get())
        if k == "webcam":
            s.device = self.v_dev.get().strip()
            m = self.modes.get(self.v_mode.get())
            s.dev_format, s.dev_size, s.dev_fps = m if m else ("", "", 0)
            if not s.device:
                messagebox.showerror("Source", "Pick a webcam / capture device.", parent=self)
                return
        if k in ("image", "video"):
            s.path = self.v_path.get().strip()
            if not os.path.isfile(s.path):
                messagebox.showerror("Source", "Choose a file that exists.", parent=self)
                return
        if k == "text":
            s.text = self.v_text.get()
        if k in ("text", "clock"):
            try:
                s.size_pct = max(1.0, min(30.0, float(self.v_size.get())))
            except ValueError:
                pass
            s.color, s.box, s.centered = self.v_color.get().strip() or "white", bool(self.v_box.get()), bool(self.v_centered.get())
        if k == "color":
            s.color = self.v_color.get().strip() or "#14162a"
        if k not in ("text", "clock"):
            try:
                w = max(2.0, min(100.0, float(self.v_w.get())))
            except ValueError:
                w = s.w_pct
            if k in ("image", "video"):
                ratio = self.app._image_aspect(s.path) * 16 / 9      # box height in % for this width
            elif k == "color":
                ratio = s.h_pct / s.w_pct if s.w_pct else 1
            else:
                ratio = 1.0                                          # 16:9 sources fill a 16:9 canvas proportionally
            place = self.v_place.get()
            if place == "Full screen":
                s.x_pct, s.y_pct, s.w_pct, s.h_pct = 0, 0, 100, 100
            else:
                if abs(w - s.w_pct) > 0.05 or (k in ("image", "video") and s.path != self.src.path) or self.new:
                    s.w_pct, s.h_pct = w, w * ratio
                m = 2
                pos = {"Top-left": (m, m), "Top-right": (100 - m - s.w_pct, m), "Bottom-left": (m, 100 - m - s.h_pct),
                       "Bottom-right": (100 - m - s.w_pct, 100 - m - s.h_pct),
                       "Centre": ((100 - s.w_pct) / 2, (100 - s.h_pct) / 2)}.get(place)
                if pos:
                    s.x_pct, s.y_pct = pos
        self.result = s
        self.destroy()


class ScheduleDialog(Modal):
    def __init__(self, parent, sch: Schedule, profiles):
        super().__init__(parent, "Scheduled task")
        f = Form(self.body)
        self.v_name, _ = f.entry("Name", sch.name)
        ttk.Label(self.body, text="Days").grid(row=f.row, column=0, sticky="w")
        dayf = ttk.Frame(self.body, style="Panel.TFrame")
        dayf.grid(row=f.row, column=1, columnspan=2, sticky="w")
        self.v_days = []
        for i, d in enumerate(DAYS):
            v = tk.BooleanVar(value=i in sch.days)
            ttk.Checkbutton(dayf, text=d, variable=v).pack(side="left")
            self.v_days.append(v)
        f.row += 1
        self.v_start, _ = f.entry("Start time (HH:MM)", sch.start)
        self.v_dur = f.spin("Duration (minutes)", sch.duration_min, 1, 1440)
        self.v_action = f.combo("Action", {"record": "Record", "stream": "Stream", "both": "Stream + record"}[sch.action],
                                ["Record", "Stream", "Stream + record"])
        self.v_prof = f.combo("Use profile", sch.profile or "(current settings)", ["(current settings)"] + profiles)
        self.v_on = f.check("Enabled", sch.enabled)
        f.note("CastForge must be running (it can sit in the system tray).", 380)
        self.buttons()

    def ok(self):
        try:
            hh, mm = [int(x) for x in self.v_start.get().split(":")]
            assert 0 <= hh < 24 and 0 <= mm < 60
            dur = int(self.v_dur.get())
        except Exception:
            messagebox.showerror("Schedule", "Enter the start as HH:MM (24-hour) and minutes as a number.", parent=self)
            return
        action = {"Record": "record", "Stream": "stream", "Stream + record": "both"}[self.v_action.get()]
        prof = "" if self.v_prof.get().startswith("(") else self.v_prof.get()
        self.result = Schedule(self.v_name.get().strip() or "Schedule", bool(self.v_on.get()),
                               [i for i, v in enumerate(self.v_days) if v.get()], f"{hh:02d}:{mm:02d}", dur, action, prof)
        self.destroy()


# ====================================================================== list managers
class ListWindow(tk.Toplevel):
    """Generic list with Add/Edit/Remove, used for texts and schedules."""

    def __init__(self, app, title, columns, get_items, render, edit, on_change, size="560x360"):
        super().__init__(app.root)
        self.app, self.get_items, self.render, self.edit, self.on_change = app, get_items, render, edit, on_change
        self.title(title)
        self.configure(bg=PANEL)
        self.geometry(size)
        self.tree = ttk.Treeview(self, columns=[c for c, _, _ in columns], show="headings", selectmode="browse")
        for c, t, w in columns:
            self.tree.heading(c, text=t)
            self.tree.column(c, width=w, anchor="w")
        self.tree.pack(fill="both", expand=True, padx=10, pady=10)
        self.tree.bind("<Double-1>", lambda e: self._edit())
        bar = ttk.Frame(self, style="Panel.TFrame")
        bar.pack(fill="x", padx=10, pady=(0, 10))
        for t, c in (("Add", self._add), ("Edit", self._edit), ("Remove", self._remove)):
            ttk.Button(bar, text=t, command=c).pack(side="left", padx=(0, 6))
        ttk.Button(bar, text="Close", command=self.destroy).pack(side="right")
        self.refresh()

    def refresh(self):
        self.tree.delete(*self.tree.get_children())
        for i, it in enumerate(self.get_items()):
            self.tree.insert("", "end", iid=str(i), values=self.render(it))

    def _sel(self):
        s = self.tree.selection()
        return int(s[0]) if s else None

    def _add(self):
        r = self.edit(None)
        if r:
            self.get_items().append(r)
            self.on_change()
            self.refresh()

    def _edit(self):
        i = self._sel()
        if i is None:
            return
        r = self.edit(self.get_items()[i])
        if r:
            self.get_items()[i] = r
            self.on_change()
            self.refresh()

    def _remove(self):
        i = self._sel()
        if i is not None and messagebox.askyesno("Remove", "Remove the selected item?", parent=self):
            del self.get_items()[i]
            self.on_change()
            self.refresh()


def open_schedules(app):
    ListWindow(app, "Schedules", [("on", "On", 40), ("name", "Name", 150), ("days", "Days", 150),
                                  ("time", "Start", 60), ("dur", "Minutes", 70), ("act", "Action", 90)],
               lambda: app.s.schedules,
               lambda c: ("✓" if c.enabled else "–", c.name, " ".join(DAYS[d] for d in c.days), c.start,
                          c.duration_min, c.action),
               lambda c: ScheduleDialog(app.root, c or Schedule(), config.list_profiles()).run(),
               app.save, "640x360")


# ====================================================================== progress
class ProgressDialog(tk.Toplevel):
    def __init__(self, parent, title):
        super().__init__(parent)
        self.title(title)
        self.configure(bg=PANEL)
        self.transient(parent)
        self.resizable(False, False)
        self.lbl = ttk.Label(self, text="", width=50)
        self.lbl.pack(padx=16, pady=(14, 6))
        self.bar = ttk.Progressbar(self, length=360, mode="determinate", maximum=100)
        self.bar.pack(padx=16, pady=(0, 14))

    def set(self, pct, text=""):
        try:
            self.bar["value"] = pct
            if text:
                self.lbl.configure(text=text)
        except tk.TclError:
            pass


# ====================================================================== uploads
class UploadsWindow(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app.root)
        self.app = app
        self.title("YouTube uploads")
        self.configure(bg=PANEL)
        self.geometry("820x360")
        cols = (("file", "File", 260), ("kind", "Type", 70), ("title", "Title", 230), ("status", "Status", 90),
                ("pct", "Progress", 70))
        self.tree = ttk.Treeview(self, columns=[c for c, _, _ in cols], show="headings")
        for c, t, w in cols:
            self.tree.heading(c, text=t)
            self.tree.column(c, width=w, anchor="w")
        self.tree.pack(fill="both", expand=True, padx=10, pady=10)
        bar = ttk.Frame(self, style="Panel.TFrame")
        bar.pack(fill="x", padx=10, pady=(0, 10))
        ttk.Button(bar, text="Upload a file…", command=self._add).pack(side="left")
        ttk.Button(bar, text="Retry", command=self._retry).pack(side="left", padx=6)
        ttk.Button(bar, text="Cancel", command=self._cancel).pack(side="left")
        ttk.Button(bar, text="Open on YouTube", command=self._open).pack(side="left", padx=6)
        self.err = ttk.Label(bar, style="Muted.TLabel")
        self.err.pack(side="left", padx=10)
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._show_err())
        self._poll()

    def _poll(self):
        if not self.winfo_exists():
            return
        sel = self.tree.selection()
        self.tree.delete(*self.tree.get_children())
        for i, j in enumerate(self.app.uploads.jobs):
            self.tree.insert("", "end", iid=str(i), values=(os.path.basename(j.path), j.kind, j.title, j.status,
                                                             f"{j.progress:.0f}%"))
        if sel and self.tree.exists(sel[0]):
            self.tree.selection_set(sel[0])
        self.after(1000, self._poll)

    def _job(self):
        s = self.tree.selection()
        return self.app.uploads.jobs[int(s[0])] if s else None

    def _show_err(self):
        j = self._job()
        self.err.configure(text=(j.error[:120] if j and j.error else ""))

    def _add(self):
        p = filedialog.askopenfilename(parent=self, filetypes=[("Video", "*.mp4 *.mkv *.mov"), ("All", "*.*")])
        if p:
            kind = "short" if "_vertical" in os.path.basename(p) else "main"
            self.app.uploads.add(p, kind)

    def _retry(self):
        j = self._job()
        if j:
            self.app.uploads.retry(j)

    def _cancel(self):
        j = self._job()
        if j and j.status in ("queued", "uploading"):
            j.cancel.set()

    def _open(self):
        j = self._job()
        if j and j.video_id:
            webbrowser.open(f"https://studio.youtube.com/video/{j.video_id}/edit")


# ====================================================================== chat
class ChatWindow(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app.root)
        from .chat import TwitchChat, YouTubeChat
        self.app = app
        self.title("Live chat")
        self.configure(bg=PANEL)
        self.geometry("420x600")
        top = ttk.Frame(self, style="Panel.TFrame")
        top.pack(fill="x", padx=8, pady=6)
        self.v_top = tk.BooleanVar(value=False)
        ttk.Checkbutton(top, text="Always on top", variable=self.v_top,
                        command=lambda: self.attributes("-topmost", self.v_top.get())).pack(side="left")
        self.status = ttk.Label(self, style="Muted.TLabel", wraplength=400, justify="left")
        self.status.pack(fill="x", padx=8)
        self.text = tk.Text(self, bg=PANEL2, fg=FG, wrap="word", font=("Segoe UI", 10), bd=0, padx=8, pady=6)
        self.text.pack(fill="both", expand=True, padx=8, pady=8)
        self.text.configure(state="disabled")
        self.text.tag_configure("Twitch", foreground="#a970ff", font=FONT_B)
        self.text.tag_configure("YouTube", foreground="#ff4e45", font=FONT_B)
        self.clients = []
        self.pending = []
        self.lock = threading.Lock()
        s = app.s
        if s.twitch_channel:
            self.clients.append(TwitchChat(s.twitch_channel, self._msg, self._status))
        yt = app.get_youtube()
        if yt:
            self.clients.append(YouTubeChat(yt, self._msg, self._status))
        if not self.clients:
            self._status("Add your Twitch channel name and/or connect YouTube in Settings → YouTube & Chat.")
        self.protocol("WM_DELETE_WINDOW", self.close)
        self._pump()

    def _msg(self, platform, author, text, color):
        with self.lock:
            self.pending.append((platform, author, text))

    def _status(self, text):
        with self.lock:
            self.pending.append(("status", "", text))

    def _pump(self):
        if not self.winfo_exists():
            return
        with self.lock:
            items, self.pending = self.pending, []
        if items:
            self.text.configure(state="normal")
            for platform, author, text in items:
                if platform == "status":
                    self.status.configure(text=text)
                    continue
                badge = "TW" if platform == "Twitch" else "YT"
                self.text.insert("end", f"[{badge}] {author}: ", platform)
                self.text.insert("end", text + "\n")
            lines = int(self.text.index("end-1c").split(".")[0])
            if lines > 1500:
                self.text.delete("1.0", f"{lines - 1200}.0")
            self.text.see("end")
            self.text.configure(state="disabled")
        self.after(250, self._pump)

    def close(self):
        for c in self.clients:
            c.stop()
        self.destroy()


# ====================================================================== settings
class SettingsDialog(Modal):
    def __init__(self, app):
        super().__init__(app.root, "Settings", "760x720")
        self.app = app
        s = app.s
        self.enc_map = {}
        nb = ttk.Notebook(self.body)
        nb.pack(fill="both", expand=True)

        def tab(name):
            fr = ttk.Frame(nb, padding=14, style="Panel.TFrame")
            nb.add(fr, text=name)
            return Form(fr)

        # ---- recording
        f = tab("Recording")
        self.v_rres = f.combo("Resolution", s.rec_resolution, list(RESOLUTIONS))
        self.v_rfps = f.combo("Frame rate", str(s.rec_fps), ["24", "25", "30", "50", "60", "120"])
        self.v_renc = self._enc(f, "Encoder", s.rec_encoder, RECORD_ENCODERS)
        self.v_rbr = f.spin("Video bitrate (Mbps)", s.rec_bitrate_mbps, 5, 1000)
        self.v_rfmt = f.combo("Container", s.rec_format, ["mkv", "mp4"])
        self.v_rab = f.combo("Audio bitrate (kbps)", str(s.rec_audio_kbps), ["128", "192", "256", "320"])
        self.v_rdir = f.path("Folder", s.rec_folder, folder=True)
        self.v_split = f.spin("Split every N minutes (0 = off)", s.rec_split_minutes, 0, 600)
        self.v_disk = f.spin("Warn when disk has less than (minutes)", s.disk_warn_minutes, 1, 240)
        self.v_gpuup = f.check("Upscale 5K/8K recordings on the NVIDIA GPU (much faster)", s.gpu_upscale)
        self.v_fullres = f.check("Build scenes at full 5K/8K (only for an 8K screen + very fast CPU)", s.compose_full_res)
        f.note("8K needs an HEVC or AV1 GPU encoder: NVIDIA GTX 10/RTX (hevc_nvenc), RTX 40+ (av1_nvenc), recent "
               "AMD (hevc_amf/av1_amf) or Intel Arc (av1_qsv). Suggested: 8K30 ≈ 120–200 Mbps, 8K60 ≈ 200–300 Mbps. "
               "MKV and the fragmented MP4 used here both survive crashes.")

        # ---- shorts
        f = tab("Shorts")
        self.v_vert = f.check("Also record a vertical 1080×1920 copy while recording", s.vertical_enabled)
        self.v_vmode = f.combo("Layout", VERTICAL_MODES.get(s.vertical_mode), list(VERTICAL_MODES.values()))
        self.v_vx = f.spin("Crop position (0 = left, 50 = centre, 100 = right)", s.vertical_crop_x_pct, 0, 100, 5)
        self.v_venc = self._enc(f, "Encoder", s.vertical_encoder, STREAM_ENCODERS)
        self.v_vbr = f.spin("Bitrate (kbps)", s.vertical_bitrate_kbps, 2000, 60000, 500)
        self.v_vclips = f.check("Make a vertical copy of every saved replay clip", s.vertical_clips)
        f.note("“Webcam on top” needs the webcam overlay switched on; it shows your camera in the top third and "
               "the game below. YouTube treats vertical videos up to 3 minutes as Shorts.")

        # ---- streaming
        f = tab("Streaming")
        self.v_sres = f.combo("Output resolution", s.stream_resolution,
                              [k for k, (w, h) in RESOLUTIONS.items() if w <= 3840])
        self.v_sfps = f.combo("Frame rate", str(s.stream_fps), ["30", "60"])
        self.v_senc = self._enc(f, "Encoder", s.stream_encoder, STREAM_ENCODERS)
        self.v_sbr = f.spin("Video bitrate (kbps)", s.stream_bitrate_kbps, 500, 51000, 250)
        self.v_sab = f.combo("Audio bitrate (kbps)", str(s.stream_audio_kbps), ["96", "128", "160", "192", "320"])
        f.button("Test my upload speed…", app.speed_test)
        f.note("One encode goes to every destination, so upload must cover bitrate × destinations "
               "(e.g. 6000 kbps × 3 = 18 Mbps + headroom). 1080p60 ≈ 6000 kbps (Twitch's usual cap); "
               "YouTube 1080p60 ≈ 9000–12000 kbps. Each platform reconnects on its own if it drops.")

        # ---- replay
        f = tab("Replay")
        self.v_rpsec = f.spin("Keep the last (seconds)", s.replay_seconds, 10, 600, 5)
        self.v_rpres = f.combo("Resolution", s.replay_resolution, list(RESOLUTIONS))
        self.v_rpfps = f.combo("Frame rate", str(s.replay_fps), ["30", "60"])
        self.v_rpenc = self._enc(f, "Encoder", s.replay_encoder, RECORD_ENCODERS)
        self.v_rpbr = f.spin("Bitrate (kbps)", s.replay_bitrate_kbps, 2000, 200000, 1000)
        f.note("Start the replay buffer, then press the Save Replay hotkey (default Ctrl+Alt+C) after a great "
               "moment. Clips go to your recordings folder → Clips.")

        # ---- hotkeys
        f = tab("Hotkeys")
        self.v_hk = {}
        for key, label in HOTKEY_LABELS.items():
            self.v_hk[key], _ = f.entry(label, s.hotkeys.get(key, DEFAULT_HOTKEYS.get(key, "")))
        f.note("Global hotkeys work while you're in a game. Examples: ctrl+alt+r, ctrl+shift+f9, alt+num1, "
               "ctrl+alt+right. Leave empty to disable. In the app window F8 = preview, F9 = record, F10 = stream.")

        # ---- youtube & chat
        f = tab("YouTube & Chat")
        self.v_twitch, _ = f.entry("Twitch channel (for chat)", s.twitch_channel)
        self.v_ycs = f.path("Google OAuth client file", s.yt_client_secret, types=[("JSON", "*.json")])
        self.yt_status = ttk.Label(f.p, text="Connected" if s.yt_token else "Not connected",
                                   foreground=GREEN if s.yt_token else MUTED)
        self.yt_status.grid(row=f.row, column=1, sticky="w")
        btns = ttk.Frame(f.p, style="Panel.TFrame")
        btns.grid(row=f.row, column=2, sticky="e")
        ttk.Button(btns, text="Connect", command=self._yt_connect).pack(side="left")
        ttk.Button(btns, text="Disconnect", command=self._yt_disconnect).pack(side="left", padx=4)
        f.row += 1
        self.v_yum = f.check("Auto-upload recordings when they finish", s.yt_upload_main)
        self.v_yuv = f.check("Auto-upload vertical recordings as Shorts", s.yt_upload_vertical)
        self.v_yuc = f.check("Auto-upload saved replay clips (vertical copy if made)", s.yt_upload_clips)
        self.v_ypriv = f.combo("Privacy", s.yt_privacy, ["private", "unlisted", "public"])
        self.v_ytm, _ = f.entry("Title (recordings)", s.yt_title_main)
        self.v_yts, _ = f.entry("Title (Shorts/clips)", s.yt_title_short)
        self.v_ydesc, _ = f.entry("Description", s.yt_description)
        self.v_ytags, _ = f.entry("Tags (comma separated)", s.yt_tags)
        f.note("Placeholders: {date} {time} {file}. One-time setup: Google Cloud Console → create a project → "
               "enable “YouTube Data API v3” → OAuth consent screen (add yourself as a test user) → Credentials → "
               "OAuth client ID → Desktop app → download the JSON and choose it above. Until Google reviews your "
               "project, YouTube keeps API uploads private – change them to public in YouTube Studio.")

        # ---- accounts
        f = tab("Accounts")
        f.note("Connect accounts so CastForge fills in (and refreshes) your stream keys. You sign in on the "
               "platform's own website – CastForge never sees your password.")
        self.v_twid, _ = f.entry("Twitch Client ID", s.twitch_client_id)
        self._acct_row(f, "Twitch", "twitch_token")
        f.note("One-time: dev.twitch.tv/console → Register Your Application → any name, OAuth Redirect URL "
               "http://localhost, Category “Broadcaster Suite”, Client Type “Public” → Create → copy the Client ID.")
        self.v_kid, _ = f.entry("Kick Client ID", s.kick_client_id)
        self.v_ksec, _ = f.entry("Kick Client Secret", s.kick_client_secret, show="•")
        self._acct_row(f, "Kick", "kick_token")
        f.note("One-time: kick.com → Settings → Developer → Create app → Redirect URL "
               "http://localhost:53682/callback, tick “Read channel information” and “Read stream key” → copy the "
               "Client ID and Secret.")
        f.note("YouTube uses the Google sign-in on the YouTube & Chat tab. Facebook, TikTok and X don't allow apps "
               "to fetch stream keys – paste those keys by hand.")
        f.note("To link a destination: Multistream → Add/Edit → pick the platform → 🔗 Connect account.")

        # ---- updates
        f = tab("Updates")
        ttk.Label(f.p, text=f"Installed version: {__version__}", font=FONT_B).grid(row=f.row, column=0,
                                                                                   columnspan=3, sticky="w")
        f.row += 1
        self.v_usrc, _ = f.entry("Update source (optional)", s.update_source)
        self.v_uauto = f.check("Check for updates when CastForge starts", s.update_auto_check)
        bar = ttk.Frame(f.p, style="Panel.TFrame")
        bar.grid(row=f.row, column=1, columnspan=2, sticky="w", pady=6)
        ttk.Button(bar, text="Install update from file…", command=app.install_update_from_file).pack(side="left")
        ttk.Button(bar, text="Check now", command=lambda: (self._save_update_src(), app.check_updates(True))
                   ).pack(side="left", padx=6)
        f.row += 1
        f.note("Simplest: build a new version (build_installer.bat) and use “Install update from file…” to pick "
               "the new CastForge-Setup-x.y.z.exe. For automatic checks, set the source to a GitHub repo "
               "(e.g. yourname/castforge – see README), a URL to a latest.json, or a shared folder where you "
               "drop new setup files. Your settings, keys and profiles are kept.")

        # ---- general
        f = tab("General")
        self.v_ff = f.path("FFmpeg path", s.ffmpeg_path or (app.ff or ""), types=[("ffmpeg", "ffmpeg*"), ("All", "*.*")])
        f.note(f"Detected: {engine.ffmpeg_version(app.ff) if app.ff else 'not found'}  ·  game capture "
               f"{'available' if 'gfxcapture' in app.filters else 'needs FFmpeg 8.1+'}")
        self.v_pfps = f.spin("Preview FPS", s.preview_fps, 1, 30)
        self.v_pw = f.combo("Preview width", str(s.preview_width), ["640", "854", "960", "1280"])
        self.v_trans = f.combo("Scene transition", "Fade" if s.transition == "fade" else "Cut", ["Fade", "Cut"])
        self.v_tray = f.check("Minimise to the system tray", s.minimize_to_tray)
        self.v_af = f.check("Auto-fix problems (restart and repair automatically when something fails)", s.autofix_enabled)
        self.v_afq = f.check("Lower recording/stream quality if my PC can't keep up", s.autofix_quality)
        self.v_afb = f.check("Lower the stream bitrate if my upload can't keep up", s.autofix_bitrate)
        self.v_gate = f.spin("Mic noise gate threshold (dB)", s.mic_gate_db, -80, -10)
        self.v_msync = f.spin("Mic sync offset (ms)", s.mic_sync_ms, -2000, 2000, 10)
        self.v_dsync = f.spin("Desktop / capture audio sync offset (ms)", s.desktop_sync_ms, -2000, 2000, 10)
        f.note("Sync offset: if you hear things BEFORE you see them, use a positive number (e.g. 150). If you hear "
               "them AFTER, use a negative number. A capture card's own sound is synced automatically.")
        self.v_dn = f.spin("Mic noise suppression strength (20–80)", s.mic_denoise_strength, 20, 80, 5)
        f.button("Re-detect encoders", self._redetect)
        self.enc_info = ttk.Label(f.p, style="Muted.TLabel", justify="left")
        self.enc_info.grid(row=f.row, column=0, columnspan=3, sticky="w")
        self._fill_enc_info()
        self.buttons("Save")

    # ---- helpers
    def _acct_row(self, f, label, attr):
        on = bool(getattr(self.app.s, attr))
        lbl = ttk.Label(f.p, text=f"{label}: connected" if on else f"{label}: not connected",
                        foreground=GREEN if on else MUTED)
        lbl.grid(row=f.row, column=1, sticky="w")

        def disconnect():
            setattr(self.app.s, attr, "")
            self.app.save()
            lbl.configure(text=f"{label}: not connected", foreground=MUTED)
        ttk.Button(f.p, text="Disconnect", command=disconnect).grid(row=f.row, column=2, sticky="e")
        f.row += 1

    def _enc_values(self, candidates):
        enc = self.app.encoders
        out = []
        for n in candidates:
            if enc and n not in enc:
                continue
            lab = enc_label(n, enc.get(n) if enc else None)
            self.enc_map[lab] = n
            out.append(lab)
        return out

    def _enc(self, f, label, value, candidates):
        labels = self._enc_values(candidates)
        cur = next((l for l in labels if self.enc_map[l] == value), value)
        return f.combo(label, cur, labels)

    def _encname(self, v):
        return self.enc_map.get(v.get(), v.get().split()[0])

    def _fill_enc_info(self):
        enc = self.app.encoders
        self.enc_info.configure(text=("Encoders tested on this PC:\n  " + "\n  ".join(enc_label(n, i) for n, i in enc.items()))
                                if enc else "Encoder detection is running…")

    def _redetect(self):
        self.enc_info.configure(text="Testing encoders – this can take up to a minute…")

        def work():
            self.app.encoders = engine.probe_all_encoders(self.app.ff)
            self.app.save_encoder_cache()
            self.after(0, self._fill_enc_info)
        if self.app.ff:
            threading.Thread(target=work, daemon=True).start()

    def _save_update_src(self):
        self.app.s.update_source = self.v_usrc.get().strip()

    def _yt_connect(self):
        path = self.v_ycs.get().strip()
        if not os.path.isfile(path):
            messagebox.showerror("YouTube", "Choose your Google OAuth client JSON file first.", parent=self)
            return
        self.yt_status.configure(text="Waiting for sign-in in your browser…", foreground=AMBER)

        def work():
            from .youtube import sign_in, YouTube
            try:
                token = sign_in(path)
                title = YouTube(path, token).channel_title()
                self.app.s.yt_client_secret, self.app.s.yt_token = path, token
                self.app.save()
                self.app._yt = None
                self.after(0, lambda: self.yt_status.configure(text=f"Connected: {title}", foreground=GREEN))
            except Exception as e:
                self.after(0, lambda: self.yt_status.configure(text=f"Failed: {e}"[:90], foreground=RED))
        threading.Thread(target=work, daemon=True).start()

    def _yt_disconnect(self):
        self.app.s.yt_token = ""
        self.app._yt = None
        self.app.save()
        self.yt_status.configure(text="Not connected", foreground=MUTED)

    def ok(self):
        s = self.app.s
        try:
            s.rec_resolution, s.rec_fps = self.v_rres.get(), int(self.v_rfps.get())
            s.rec_encoder, s.rec_bitrate_mbps = self._encname(self.v_renc), int(self.v_rbr.get())
            s.rec_format, s.rec_audio_kbps = self.v_rfmt.get(), int(self.v_rab.get())
            s.rec_folder, s.rec_split_minutes = self.v_rdir.get().strip(), int(self.v_split.get())
            s.disk_warn_minutes = int(self.v_disk.get())
            s.gpu_upscale, s.compose_full_res = bool(self.v_gpuup.get()), bool(self.v_fullres.get())
            s.vertical_enabled = bool(self.v_vert.get())
            s.vertical_mode = next(k for k, v in VERTICAL_MODES.items() if v == self.v_vmode.get())
            s.vertical_crop_x_pct, s.vertical_encoder = int(self.v_vx.get()), self._encname(self.v_venc)
            s.vertical_bitrate_kbps, s.vertical_clips = int(self.v_vbr.get()), bool(self.v_vclips.get())
            s.stream_resolution, s.stream_fps = self.v_sres.get(), int(self.v_sfps.get())
            s.stream_encoder, s.stream_bitrate_kbps = self._encname(self.v_senc), int(self.v_sbr.get())
            s.stream_audio_kbps = int(self.v_sab.get())
            s.replay_seconds, s.replay_resolution = int(self.v_rpsec.get()), self.v_rpres.get()
            s.replay_fps, s.replay_encoder = int(self.v_rpfps.get()), self._encname(self.v_rpenc)
            s.replay_bitrate_kbps = int(self.v_rpbr.get())
            s.preview_fps, s.preview_width = int(self.v_pfps.get()), int(self.v_pw.get())
            s.mic_gate_db, s.mic_denoise_strength = int(self.v_gate.get()), int(self.v_dn.get())
            s.mic_sync_ms, s.desktop_sync_ms = int(float(self.v_msync.get())), int(float(self.v_dsync.get()))
        except (ValueError, StopIteration):
            messagebox.showerror("Settings", "Please enter whole numbers for bitrates, FPS and minutes.", parent=self)
            return
        s.hotkeys = {k: v.get().strip().lower() for k, v in self.v_hk.items()}
        bad = [HOTKEY_LABELS[k] for k, v in s.hotkeys.items() if v and not platform_win.parse_hotkey(v)]
        if bad:
            messagebox.showwarning("Hotkeys", "These hotkeys aren't valid and were ignored:\n" + "\n".join(bad), parent=self)
        s.twitch_channel = self.v_twitch.get().strip()
        s.twitch_client_id = self.v_twid.get().strip()
        s.kick_client_id, s.kick_client_secret = self.v_kid.get().strip(), self.v_ksec.get().strip()
        s.yt_client_secret = self.v_ycs.get().strip()
        s.yt_upload_main, s.yt_upload_vertical = bool(self.v_yum.get()), bool(self.v_yuv.get())
        s.yt_upload_clips, s.yt_privacy = bool(self.v_yuc.get()), self.v_ypriv.get()
        s.yt_title_main, s.yt_title_short = self.v_ytm.get(), self.v_yts.get()
        s.yt_description, s.yt_tags = self.v_ydesc.get(), self.v_ytags.get()
        s.update_source, s.update_auto_check = self.v_usrc.get().strip(), bool(self.v_uauto.get())
        s.transition = "fade" if self.v_trans.get() == "Fade" else "cut"
        s.minimize_to_tray = bool(self.v_tray.get())
        s.autofix_enabled, s.autofix_quality = bool(self.v_af.get()), bool(self.v_afq.get())
        s.autofix_bitrate = bool(self.v_afb.get())
        ffp = self.v_ff.get().strip()
        if ffp and ffp != (self.app.ff or ""):
            s.ffmpeg_path = ffp
        s.encoders_chosen = True
        self.destroy()
        self.app.on_settings_saved(ffmpeg_changed=bool(ffp and ffp != (self.app.ff or "")))
