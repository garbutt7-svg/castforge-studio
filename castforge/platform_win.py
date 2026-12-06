"""Windows-only helpers via ctypes (no extra packages). Safe no-ops elsewhere.

- DPI awareness, monitor & window enumeration (with process exe for game capture)
- DPAPI encryption for stream keys / tokens
- single-instance mutex (also lets the installer close the app before updating)
- system tray icon + global hotkeys, on their own thread with a Win32 message loop
"""
from __future__ import annotations

import base64
import ctypes
import os
import queue
import sys
import threading

IS_WIN = sys.platform.startswith("win")
MUTEX_NAME = "CastForgeStudioMutex"

if IS_WIN:
    from ctypes import wintypes as wt
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    LRESULT = ctypes.c_ssize_t


def enable_dpi_awareness():
    if not IS_WIN:
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass


_mutex = None


def acquire_single_instance() -> bool:
    """False if another copy is already running."""
    global _mutex
    if not IS_WIN:
        return True
    kernel32.CreateMutexW.restype = wt.HANDLE
    _mutex = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    return ctypes.get_last_error() != 183  # ERROR_ALREADY_EXISTS


def list_monitors():
    """[(x, y, w, h, is_primary), ...] in physical pixels, primary first."""
    if not IS_WIN:
        return [(0, 0, 1920, 1080, True)]

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT), ("dwFlags", wt.DWORD)]

    mons = []
    proto = ctypes.WINFUNCTYPE(ctypes.c_int, wt.HMONITOR, wt.HDC, ctypes.POINTER(wt.RECT), wt.LPARAM)

    def cb(hmon, hdc, rect, lparam):
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        user32.GetMonitorInfoW(hmon, ctypes.byref(mi))
        r = mi.rcMonitor
        mons.append((r.left, r.top, r.right - r.left, r.bottom - r.top, bool(mi.dwFlags & 1)))
        return 1

    user32.EnumDisplayMonitors(0, 0, proto(cb), 0)
    mons.sort(key=lambda m: (not m[4], m[0], m[1]))
    return mons or [(0, 0, 1920, 1080, True)]


def _exe_of(hwnd) -> str:
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    kernel32.OpenProcess.restype = wt.HANDLE
    h = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wt.DWORD(1024)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value)
    finally:
        kernel32.CloseHandle(h)
    return ""


def list_windows():
    """[(title, exe), ...] for visible top-level windows."""
    if not IS_WIN:
        return []
    out, seen = [], set()
    proto = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)

    def cb(hwnd, lparam):
        if user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                t = buf.value.strip()
                if t and t not in seen and t not in ("Program Manager", "Settings"):
                    seen.add(t)
                    out.append((t, _exe_of(hwnd)))
        return True

    user32.EnumWindows(proto(cb), 0)
    return sorted(out, key=lambda x: x[0].lower())


# ------------------------------------------------------------------ DPAPI
if IS_WIN:
    class _BLOB(ctypes.Structure):
        _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data: bytes):
    buf = ctypes.create_string_buffer(data, len(data))
    return _BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def protect(text: str) -> str:
    if not text:
        return ""
    if not IS_WIN:
        return "plain:" + text
    inp, _keep = _blob(text.encode("utf-8"))
    out = _BLOB()
    if not crypt32.CryptProtectData(ctypes.byref(inp), None, None, None, None, 0, ctypes.byref(out)):
        return "plain:" + text
    data = ctypes.string_at(out.pbData, out.cbData)
    kernel32.LocalFree(out.pbData)
    return "dpapi:" + base64.b64encode(data).decode()


def unprotect(stored: str) -> str:
    if not stored:
        return ""
    if stored.startswith("plain:"):
        return stored[6:]
    if stored.startswith("dpapi:") and IS_WIN:
        inp, _keep = _blob(base64.b64decode(stored[6:]))
        out = _BLOB()
        if crypt32.CryptUnprotectData(ctypes.byref(inp), None, None, None, None, 0, ctypes.byref(out)):
            data = ctypes.string_at(out.pbData, out.cbData)
            kernel32.LocalFree(out.pbData)
            return data.decode("utf-8")
    return ""


# ------------------------------------------------------------------ hotkeys
MODS = {"alt": 0x1, "ctrl": 0x2, "control": 0x2, "shift": 0x4, "win": 0x8}
NAMED_VK = {"space": 0x20, "pageup": 0x21, "pagedown": 0x22, "end": 0x23, "home": 0x24, "left": 0x25,
            "up": 0x26, "right": 0x27, "down": 0x28, "insert": 0x2D, "delete": 0x2E, "pause": 0x13,
            "scrolllock": 0x91, "printscreen": 0x2C, "tab": 0x09, "enter": 0x0D, "backspace": 0x08}


def parse_hotkey(text: str):
    """'ctrl+alt+r' -> (modifiers, vk) or None."""
    if not text:
        return None
    mods, vk = 0, None
    for part in [p.strip().lower() for p in text.replace(" ", "").split("+") if p.strip()]:
        if part in MODS:
            mods |= MODS[part]
        elif part in NAMED_VK:
            vk = NAMED_VK[part]
        elif len(part) >= 2 and part[0] == "f" and part[1:].isdigit() and 1 <= int(part[1:]) <= 24:
            vk = 0x70 + int(part[1:]) - 1
        elif part.startswith("num") and part[3:].isdigit():
            vk = 0x60 + int(part[3:])
        elif len(part) == 1 and part.isalnum():
            vk = ord(part.upper())
        else:
            return None
    return (mods, vk) if vk else None


class Win32Integration:
    """Tray icon + global hotkeys. Events arrive on .events (a queue) as strings:
    'show', 'menu:<id>', 'hotkey:<action>'."""

    WM_TRAY = 0x8000 + 1
    WM_REREGISTER = 0x8000 + 2
    WM_TIP = 0x8000 + 3
    WM_QUIT_APP = 0x8000 + 4

    def __init__(self, tooltip="CastForge Studio", icon_path: str = "", menu=None):
        self.events: "queue.Queue[str]" = queue.Queue()
        self.tooltip = tooltip
        self.icon_path = icon_path
        self.menu = menu or [("show", "Show CastForge"), ("stream", "Start/stop streaming"),
                             ("record", "Start/stop recording"), ("save_replay", "Save replay"),
                             (None, None), ("quit", "Quit")]
        self.hotkeys: dict = {}
        self.failed_hotkeys: list = []
        self.hwnd = None
        self.ready = threading.Event()
        if IS_WIN:
            threading.Thread(target=self._thread, daemon=True).start()
            self.ready.wait(3)

    # ---- public API (any thread)
    def set_hotkeys(self, mapping: dict):
        self.hotkeys = dict(mapping)
        if self.hwnd:
            user32.PostMessageW(self.hwnd, self.WM_REREGISTER, 0, 0)

    def set_tooltip(self, text: str):
        self.tooltip = text[:120]
        if self.hwnd:
            user32.PostMessageW(self.hwnd, self.WM_TIP, 0, 0)

    def close(self):
        if self.hwnd:
            user32.PostMessageW(self.hwnd, self.WM_QUIT_APP, 0, 0)

    # ---- Win32 thread
    def _thread(self):
        try:
            self._setup_and_loop()
        except Exception as e:  # never take the app down
            self.events.put(f"error:{e}")
            self.ready.set()

    def _setup_and_loop(self):
        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

        class WNDCLASSW(ctypes.Structure):
            _fields_ = [("style", wt.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                        ("cbWndExtra", ctypes.c_int), ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON),
                        ("hCursor", wt.HANDLE), ("hbrBackground", wt.HBRUSH), ("lpszMenuName", wt.LPCWSTR),
                        ("lpszClassName", wt.LPCWSTR)]

        class NOTIFYICONDATAW(ctypes.Structure):
            _fields_ = [("cbSize", wt.DWORD), ("hWnd", wt.HWND), ("uID", wt.UINT), ("uFlags", wt.UINT),
                        ("uCallbackMessage", wt.UINT), ("hIcon", wt.HICON), ("szTip", wt.WCHAR * 128),
                        ("dwState", wt.DWORD), ("dwStateMask", wt.DWORD), ("szInfo", wt.WCHAR * 256),
                        ("uVersion", wt.UINT), ("szInfoTitle", wt.WCHAR * 64), ("dwInfoFlags", wt.DWORD),
                        ("guidItem", ctypes.c_byte * 16), ("hBalloonIcon", wt.HICON)]

        user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
        user32.DefWindowProcW.restype = LRESULT
        user32.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
                                           ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
        user32.CreateWindowExW.restype = wt.HWND
        user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
        user32.RegisterClassW.restype = wt.ATOM
        user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
        user32.RegisterHotKey.argtypes = [wt.HWND, ctypes.c_int, wt.UINT, wt.UINT]
        user32.UnregisterHotKey.argtypes = [wt.HWND, ctypes.c_int]
        user32.LoadIconW.argtypes = [wt.HINSTANCE, ctypes.c_void_p]
        user32.LoadIconW.restype = wt.HICON
        user32.CreatePopupMenu.restype = wt.HMENU
        user32.AppendMenuW.argtypes = [wt.HMENU, wt.UINT, ctypes.c_size_t, wt.LPCWSTR]
        user32.TrackPopupMenu.argtypes = [wt.HMENU, wt.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                          wt.HWND, ctypes.c_void_p]
        user32.DestroyMenu.argtypes = [wt.HMENU]
        user32.SetForegroundWindow.argtypes = [wt.HWND]
        shell32.Shell_NotifyIconW.argtypes = [wt.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
        shell32.ExtractIconW.argtypes = [wt.HINSTANCE, wt.LPCWSTR, wt.UINT]
        shell32.ExtractIconW.restype = wt.HICON
        kernel32.GetModuleHandleW.restype = wt.HMODULE
        user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
        user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
        user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
        user32.DispatchMessageW.restype = LRESULT

        hinst = kernel32.GetModuleHandleW(None)
        hicon = None
        for src in (self.icon_path, sys.executable):
            if src and os.path.isfile(src):
                hicon = shell32.ExtractIconW(hinst, src, 0)
                if hicon and hicon > 1:
                    break
                hicon = None
        if not hicon:
            hicon = user32.LoadIconW(None, 32512)  # IDI_APPLICATION

        nid = NOTIFYICONDATAW()
        ids = {}

        def register_all(hwnd):
            for hid in list(ids):
                user32.UnregisterHotKey(hwnd, hid)
            ids.clear()
            self.failed_hotkeys = []
            for n, (action, combo) in enumerate(self.hotkeys.items(), start=1):
                parsed = parse_hotkey(combo)
                if not parsed:
                    continue
                mods, vk = parsed
                if user32.RegisterHotKey(hwnd, n, mods | 0x4000, vk):  # MOD_NOREPEAT
                    ids[n] = action
                else:
                    self.failed_hotkeys.append(f"{action} ({combo})")
            if self.failed_hotkeys:
                self.events.put("hotkeys_failed:" + ", ".join(self.failed_hotkeys))

        def show_menu(hwnd):
            menu = user32.CreatePopupMenu()
            cmd_ids = {}
            for k, (key, label) in enumerate(self.menu, start=1):
                if key is None:
                    user32.AppendMenuW(menu, 0x800, 0, None)  # MF_SEPARATOR
                else:
                    user32.AppendMenuW(menu, 0, k, label)
                    cmd_ids[k] = key
            pt = wt.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.SetForegroundWindow(hwnd)
            cmd = user32.TrackPopupMenu(menu, 0x100 | 0x2, pt.x, pt.y, 0, hwnd, None)
            user32.DestroyMenu(menu)
            if cmd in cmd_ids:
                self.events.put("menu:" + cmd_ids[cmd])

        def wndproc(hwnd, msg, wparam, lparam):
            if msg == 0x0312:  # WM_HOTKEY
                action = ids.get(int(wparam))
                if action:
                    self.events.put("hotkey:" + action)
                return 0
            if msg == self.WM_TRAY:
                ev = lparam & 0xFFFF
                if ev in (0x0202, 0x0203):        # left up / double click
                    self.events.put("show")
                elif ev == 0x0205:                # right up
                    show_menu(hwnd)
                return 0
            if msg == self.WM_REREGISTER:
                register_all(hwnd)
                return 0
            if msg == self.WM_TIP:
                nid.szTip = self.tooltip
                shell32.Shell_NotifyIconW(1, ctypes.byref(nid))  # NIM_MODIFY
                return 0
            if msg == self.WM_QUIT_APP:
                for hid in list(ids):
                    user32.UnregisterHotKey(hwnd, hid)
                shell32.Shell_NotifyIconW(2, ctypes.byref(nid))  # NIM_DELETE
                user32.DestroyWindow(hwnd)
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        self._wndproc = WNDPROC(wndproc)  # keep a reference
        wc = WNDCLASSW()
        wc.lpfnWndProc = self._wndproc
        wc.hInstance = hinst
        wc.lpszClassName = "CastForgeTrayWindow"
        user32.RegisterClassW(ctypes.byref(wc))
        hwnd = user32.CreateWindowExW(0, wc.lpszClassName, "CastForge", 0, 0, 0, 0, 0, None, None, hinst, None)
        self.hwnd = hwnd
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = hwnd
        nid.uID = 1
        nid.uFlags = 0x1 | 0x2 | 0x4  # NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = self.WM_TRAY
        nid.hIcon = hicon
        nid.szTip = self.tooltip
        shell32.Shell_NotifyIconW(0, ctypes.byref(nid))  # NIM_ADD
        register_all(hwnd)
        self.ready.set()
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
