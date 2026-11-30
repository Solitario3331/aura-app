"""'Atlas is using your PC' indicator: a soft breathing glow around every screen, a ring that follows the mouse,
and a small pill with a Stop button.

Started by agent.py (pc tools) as its own process: pythonw pc_overlay.py <parent_pid>.
- Glow + ring are per-pixel-alpha layered windows (UpdateLayeredWindow): smooth, no flicker, click-through.
- Never in screenshots (WDA_EXCLUDEFROMCAPTURE), so the model does not see them.
- Stop button writes logs/pc_stop.flag (pc_control.check_stop reads it) and closes the overlay.
- Closes itself when the parent process ends.
"""
import ctypes
import math
import os
import sys
import tkinter as tk
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STOP_FLAG = ROOT / "logs" / "pc_stop.flag"
user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
try:
    user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    pass

user32.GetDC.restype = wintypes.HDC
user32.GetDC.argtypes = [wintypes.HWND]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateDIBSection.restype = wintypes.HBITMAP
gdi32.CreateDIBSection.argtypes = [wintypes.HDC, ctypes.c_void_p, wintypes.UINT, ctypes.POINTER(ctypes.c_void_p),
                                   wintypes.HANDLE, wintypes.DWORD]
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
user32.UpdateLayeredWindow.argtypes = [wintypes.HWND, wintypes.HDC, ctypes.c_void_p, ctypes.c_void_p, wintypes.HDC,
                                       ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                wintypes.UINT]

KEY = "#010203"   # transparent colour (pill only)
GLOW = 46         # glow thickness in pixels
RING = 56         # mouse ring window size


def _look_colors():
    t = os.environ.get("AURA_THEME", "")
    try:
        f = ROOT / "theme.txt"
        if not t and f.exists():
            t = f.read_text(encoding="utf-8-sig").strip()
    except OSError:
        pass
    if t.lower() == "hermes":
        return {"acc": "#8088FA", "soft": "#A4AAFF", "bg": "#16171C", "fg": "#ECEDF2", "mute": "#9A9CA8", "on": "#0E0F12"}
    return {"acc": "#4747FF", "soft": "#8A96FF", "bg": "#0B0B14", "fg": "#E8E9FF", "mute": "#8C8FB0", "on": "#FFFFFF"}


C = _look_colors()


def _rgb(h):
    return [int(h[i:i + 2], 16) for i in (1, 3, 5)]


def _mix(a, b, t):
    a, b = _rgb(a), _rgb(b)
    return "#%02x%02x%02x" % tuple(round(x + (y - x) * t) for x, y in zip(a, b))


def _px(col, a):
    """One premultiplied BGRA pixel."""
    r, g, b = _rgb(col)
    a = max(0.0, min(1.0, a))
    return bytes((round(b * a), round(g * a), round(r * a), round(255 * a)))


def _monitors():
    out = []
    proc_t = ctypes.WINFUNCTYPE(ctypes.c_int, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)

    def cb(_h, _dc, r, _l):
        rc = r.contents
        out.append((rc.left, rc.top, rc.right - rc.left, rc.bottom - rc.top))
        return 1
    user32.EnumDisplayMonitors(None, None, proc_t(cb), 0)
    out.sort(key=lambda m: (m[0] != 0 or m[1] != 0, m[0], m[1]))
    return out


def _hwnd(win):
    win.update_idletasks()
    return user32.GetParent(win.winfo_id()) or win.winfo_id()


def _style(h, click_through):
    GWL_EXSTYLE = -20
    ex = user32.GetWindowLongW(h, GWL_EXSTYLE)
    ex |= 0x80000 | 0x80 | 0x08000000 | 0x8       # layered, toolwindow, noactivate, topmost
    if click_through:
        ex |= 0x20                                # transparent to the mouse
    user32.SetWindowLongW(h, GWL_EXSTYLE, ex)
    try:
        if not os.environ.get("PC_OVERLAY_CAPTURE"):  # test switch: let a screenshot see it
            user32.SetWindowDisplayAffinity(h, 0x11)  # not in screenshots / screen capture
    except Exception:
        pass


def _alive(pid):
    h = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    code = wintypes.DWORD()
    kernel32.GetExitCodeProcess(h, ctypes.byref(code))
    kernel32.CloseHandle(h)
    return code.value == 259  # STILL_ACTIVE


def _round_rect(cv, x1, y1, x2, y2, r, **kw):
    pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
    return cv.create_polygon(pts, smooth=True, **kw)


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG),
                ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


class BLEND(ctypes.Structure):
    _fields_ = [("op", ctypes.c_ubyte), ("flags", ctypes.c_ubyte), ("alpha", ctypes.c_ubyte), ("fmt", ctypes.c_ubyte)]


class Layer:
    """A click-through window showing a BGRA picture with real per-pixel transparency."""
    _screen_dc = None

    def __init__(self, root, x, y, w, h, pixels: bytes):
        if Layer._screen_dc is None:
            Layer._screen_dc = user32.GetDC(None)
        self.win = tk.Toplevel(root)
        self.win.overrideredirect(True)
        self.win.geometry("%dx%d%+d%+d" % (w, h, x, y))
        self.hwnd = _hwnd(self.win)
        _style(self.hwnd, click_through=True)
        self.w, self.h, self.x, self.y = w, h, x, y
        bi = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
        bits = ctypes.c_void_p()
        self.dc = gdi32.CreateCompatibleDC(Layer._screen_dc)
        bmp = gdi32.CreateDIBSection(Layer._screen_dc, ctypes.byref(bi), 0, ctypes.byref(bits), None, 0)
        gdi32.SelectObject(self.dc, bmp)
        ctypes.memmove(bits, pixels, min(len(pixels), w * h * 4))
        self.alpha = -1
        self.show(255)

    def show(self, alpha, x=None, y=None):
        alpha = max(0, min(255, int(alpha)))
        moved = x is not None and (x != self.x or y != self.y)
        if alpha == self.alpha and not moved:
            return
        if x is not None:
            self.x, self.y = x, y
        self.alpha = alpha
        pt, size, src = wintypes.POINT(self.x, self.y), wintypes.SIZE(self.w, self.h), wintypes.POINT(0, 0)
        user32.UpdateLayeredWindow(self.hwnd, Layer._screen_dc, ctypes.byref(pt), ctypes.byref(size), self.dc,
                                   ctypes.byref(src), 0, ctypes.byref(BLEND(0, 0, alpha, 1)), 2)

    def to_top(self):
        user32.SetWindowPos(self.hwnd, wintypes.HWND(-1), 0, 0, 0, 0, 0x0013)  # TOPMOST, NOMOVE|NOSIZE|NOACTIVATE


def _glow_px():
    """Pixel for each distance from the screen edge: bright thin line, then a soft fade inward."""
    out = []
    for d in range(GLOW + 1):
        t = d / GLOW
        a = 0.85 * (1 - t) ** 2.4
        if d < 2:
            a = 1.0 if d == 0 else 0.9
        col = C["soft"] if d < 2 else C["acc"]
        out.append(_px(col, a))
    return out


def _edge_layers(root, l, t, w, h):
    """4 thin strips (top, bottom, left, right). Corners blend because each pixel uses its distance to the nearest edge."""
    px, T = _glow_px(), GLOW
    out = []

    def row_tb(y):  # distance y from this edge, corners use the x distance when it is smaller
        k = min(y, w // 2)
        return b"".join(px[x] for x in range(k)) + px[y] * (w - 2 * k) + b"".join(px[x] for x in range(k - 1, -1, -1))

    top = b"".join(row_tb(y) for y in range(T))
    bottom = b"".join(row_tb(y) for y in range(T - 1, -1, -1))
    out.append(Layer(root, l, t, w, T, top))
    out.append(Layer(root, l, t + h - T, w, T, bottom))
    side_h = h - 2 * T
    if side_h > 0:
        left_row = b"".join(px[x] for x in range(T))
        right_row = b"".join(px[x] for x in range(T - 1, -1, -1))
        out.append(Layer(root, l, t + T, T, side_h, left_row * side_h))
        out.append(Layer(root, l + w - T, t + T, T, side_h, right_row * side_h))
    return out


def _ring_px():
    """A soft glowing ring with a bright core, for the mouse follower."""
    S, c = RING, (RING - 1) / 2
    R, data = 15.0, bytearray()
    for y in range(S):
        for x in range(S):
            d = math.hypot(x - c, y - c)
            line = max(0.0, 1 - abs(d - R) / 1.6)
            glow = 0.35 * math.exp(-((d - R) / 5.0) ** 2)
            dot = max(0.0, 1 - d / 3.2)
            a = max(line, glow, dot)
            col = C["soft"] if (line > glow or dot > 0) else C["acc"]
            data += _px(col, a)
    return bytes(data)


def _cursor():
    p = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


class Overlay:
    def __init__(self, parent_pid):
        self.pid = parent_pid
        self.root = tk.Tk()
        self.root.withdraw()
        self.phase, self.n, self.fade = 0.0, 0, 0.0
        mons = _monitors() or [(0, 0, self.root.winfo_screenwidth(), self.root.winfo_screenheight())]
        self.layers = []
        for m in mons:
            self.layers += _edge_layers(self.root, *m)
        cx, cy = _cursor()
        self.ring = Layer(self.root, cx - RING // 2, cy - RING // 2, RING, RING, _ring_px())
        self._pill(*mons[0])
        self.tick()
        self.root.mainloop()

    def _pill(self, l, t, w, h):
        pw, ph = 430, 52
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.configure(bg=KEY)
        win.attributes("-transparentcolor", KEY, "-topmost", True)
        win.geometry("%dx%d%+d%+d" % (pw, ph, l + (w - pw) // 2, t + h - ph - 90))
        cv = tk.Canvas(win, bg=KEY, highlightthickness=0, width=pw, height=ph)
        cv.pack()
        _round_rect(cv, 1, 1, pw - 1, ph - 1, 24, fill=C["bg"], outline=_mix(C["acc"], C["bg"], .35), width=1)
        self.dot = cv.create_oval(20, ph // 2 - 5, 30, ph // 2 + 5, fill=C["acc"], outline="")
        self.halo = cv.create_oval(16, ph // 2 - 9, 34, ph // 2 + 9, outline=C["acc"], width=1)
        self.label = cv.create_text(44, ph // 2 - 8, anchor="w", text="Atlas is using your PC",
                                    fill=C["fg"], font=("Segoe UI Semibold", 10))
        cv.create_text(44, ph // 2 + 10, anchor="w", text="Mouse into a corner also stops it",
                       fill=C["mute"], font=("Segoe UI", 8))
        bx1, bx2, by1, by2 = pw - 96, pw - 12, 11, ph - 11
        self.btn = _round_rect(cv, bx1, by1, bx2, by2, 14, fill=C["acc"], outline="")
        self.btn_t = cv.create_text((bx1 + bx2) // 2, ph // 2, text="Stop", fill=C["on"], font=("Segoe UI Semibold", 10))
        for item in (self.btn, self.btn_t):
            cv.tag_bind(item, "<Button-1>", lambda e: self.stop())
            cv.tag_bind(item, "<Enter>", lambda e: (cv.itemconfig(self.btn, fill=C["soft"]), cv.config(cursor="hand2")))
            cv.tag_bind(item, "<Leave>", lambda e: (cv.itemconfig(self.btn, fill=C["acc"]), cv.config(cursor="")))
        self.cv, self.pill = cv, win
        self.pill_hwnd = _hwnd(win)
        _style(self.pill_hwnd, click_through=False)

    def tick(self):
        self.n += 1
        if self.n % 15 == 0 and not _alive(self.pid):
            self.root.destroy()
            return
        self.fade = min(1.0, self.fade + 0.06)              # gentle fade-in at the start
        self.phase += 0.045
        s = (1 - math.cos(self.phase)) / 2                  # smooth 0..1 breathing (~2.3 s)
        a = self.fade * (150 + 105 * s)
        for lay in self.layers:
            lay.show(a)
        cx, cy = _cursor()
        self.ring.show(self.fade * 255, cx - RING // 2, cy - RING // 2)
        if self.n % 15 == 0:
            self.cv.itemconfig(self.halo, outline=_mix(C["acc"], C["bg"], 1 - s))
        if self.n % 60 == 0:                                 # stay above windows the work brings to the front
            for lay in self.layers + [self.ring]:
                lay.to_top()
            user32.SetWindowPos(self.pill_hwnd, wintypes.HWND(-1), 0, 0, 0, 0, 0x0013)
        self.root.after(16, self.tick)

    def stop(self):
        try:
            STOP_FLAG.parent.mkdir(exist_ok=True)
            STOP_FLAG.write_text("stop", encoding="utf-8")
        except OSError:
            pass
        self.cv.itemconfig(self.label, text="Stopping…")
        self.root.after(700, self.root.destroy)


if __name__ == "__main__":
    Overlay(int(sys.argv[1]) if len(sys.argv) > 1 else os.getppid())
