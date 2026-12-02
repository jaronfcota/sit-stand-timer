"""
Sit/Stand Timer for Windows
---------------------------
* Tiny, resizable, always-on-top window; text scales to whatever size you make it
* Optional borderless mode (no title bar): drag anywhere to move, drag the corner grip to resize
* Window automatically simplifies as it shrinks: full -> compact -> single line ("SIT 12:34")
* System tray icon (sit/stand + paused state, tooltip with time, right-click menu)
* Independent sit / stand durations
* Start / Pause, Reset (resets the CURRENT timer), Skip
* Customizable sound for each change (tone presets, Windows system sounds, or your own .wav)
* Persistent Windows toast notification (stays until you dismiss it)

Setup (one time, for the tray icon):
    pip install pystray pillow
Without those two packages the timer still works, just with no tray icon.

Tips
    Right-click anywhere on the timer for a menu with every control.
    Double-click the time to toggle compact mode.
    Hover over the window (borderless mode) to reveal the close (x) button and resize grip.
"""

import base64
import json
import os
import queue
import subprocess
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

try:
    import winsound
except ImportError:  # not on Windows
    winsound = None

try:
    import pystray
    from PIL import Image, ImageDraw
    TRAY_OK = True
except ImportError:
    TRAY_OK = False

APP_NAME = "SitStandTimer"
CONFIG_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), APP_NAME)
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")

DEFAULTS = {
    "sit_min": 45.0,
    "stand_min": 15.0,
    "sit_sound": "Falling chime",     # played when it's time to SIT
    "stand_sound": "Rising chime",    # played when it's time to STAND
    "sit_wav": "",
    "stand_wav": "",
    "repeats": 2,
    "notify": True,
    "topmost": True,
    "compact": False,
    "borderless": True,
    "close_to_tray": True,
    "geometry": "",
    "tray_warned": False,
}

# (frequency Hz, duration ms); frequency 0 = pause
BEEP_PRESETS = {
    "Rising chime": [(659, 150), (784, 150), (988, 300)],
    "Falling chime": [(988, 150), (784, 150), (659, 300)],
    "Double beep": [(1000, 180), (0, 100), (1000, 180)],
    "Triple beep": [(900, 150), (0, 80), (900, 150), (0, 80), (900, 150)],
    "Alarm": [(880, 200), (660, 200), (880, 200), (660, 200)],
    "Soft ping": [(1250, 120)],
}
SYSTEM_SOUNDS = {
    "Windows Asterisk": "SystemAsterisk",
    "Windows Exclamation": "SystemExclamation",
    "Windows Hand": "SystemHand",
    "Windows Question": "SystemQuestion",
    "Windows Exit": "SystemExit",
}
CUSTOM = "Custom WAV file..."
SILENT = "None (silent)"
ALL_SOUNDS = list(BEEP_PRESETS) + list(SYSTEM_SOUNDS) + [CUSTOM, SILENT]

COLORS = {"sit": "#2563eb", "stand": "#16a34a"}
PAUSED_GRAY = "#6b7280"
FLASH = "#dc2626"

MIN_W, MIN_H = 70, 26          # smallest the window can be
FULL_W, FULL_H = 230, 125      # needed to show the full layout with buttons
INLINE_H = 75                  # below this height, show a single "SIT 12:34" line


# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #
def load_config():
    cfg = dict(DEFAULTS)
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg.update(json.load(f))
    except (OSError, ValueError):
        pass
    return cfg


def save_config(cfg):
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
    except OSError:
        pass


# --------------------------------------------------------------------------- #
# Sound
# --------------------------------------------------------------------------- #
def play_sound(choice, wav="", repeats=1):
    """Play a sound in a background thread so the UI never freezes."""
    if winsound is None or choice == SILENT:
        return

    def run():
        for _ in range(max(1, int(repeats))):
            if choice in BEEP_PRESETS:
                for freq, dur in BEEP_PRESETS[choice]:
                    if freq <= 0:
                        time.sleep(dur / 1000)
                    else:
                        try:
                            winsound.Beep(freq, dur)
                        except RuntimeError:
                            pass
            elif choice in SYSTEM_SOUNDS:
                try:
                    winsound.PlaySound(SYSTEM_SOUNDS[choice], winsound.SND_ALIAS)
                except RuntimeError:
                    pass
            elif choice == CUSTOM and wav and os.path.isfile(wav):
                try:
                    winsound.PlaySound(wav, winsound.SND_FILENAME)
                except RuntimeError:
                    pass
            time.sleep(0.3)

    threading.Thread(target=run, daemon=True).start()


# --------------------------------------------------------------------------- #
# Persistent Windows toast (scenario="reminder" stays on screen until dismissed)
# --------------------------------------------------------------------------- #
def show_toast(title, message):
    if os.name != "nt":
        return

    def xml_escape(s):
        return (s.replace("&", "&amp;").replace("<", "&lt;")
                 .replace(">", "&gt;").replace('"', "&quot;"))

    xml = (
        '<toast scenario="reminder" duration="long">'
        '<visual><binding template="ToastGeneric">'
        f"<text>{xml_escape(title)}</text><text>{xml_escape(message)}</text>"
        "</binding></visual>"
        '<actions><action content="Dismiss" arguments="dismiss" activationType="system"/></actions>'
        '<audio silent="true"/>'
        "</toast>"
    ).replace("'", "''")

    ps = (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null\n"
        "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null\n"
        "$x = New-Object Windows.Data.Xml.Dom.XmlDocument\n"
        f"$x.LoadXml('{xml}')\n"
        "$t = [Windows.UI.Notifications.ToastNotification]::new($x)\n"
        "$t.Tag = 'sitstand'\n"
        "$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe'\n"
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show($t)\n"
    )
    encoded = base64.b64encode(ps.encode("utf-16-le")).decode("ascii")

    def run():
        try:
            subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
                 "-EncodedCommand", encoded],
                creationflags=0x08000000,  # CREATE_NO_WINDOW
                timeout=20,
            )
        except Exception:
            pass

    threading.Thread(target=run, daemon=True).start()


# --------------------------------------------------------------------------- #
# Tray icon image
# --------------------------------------------------------------------------- #
def make_tray_image(mode, active):
    """Colored circle: up-arrow = stand, down-arrow = sit. Gray when paused."""
    color = COLORS[mode] if active else PAUSED_GRAY
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((2, 2, 62, 62), fill=color)
    if mode == "stand":
        d.polygon([(32, 14), (50, 44), (14, 44)], fill="white")   # up triangle
    else:
        d.polygon([(14, 20), (50, 20), (32, 50)], fill="white")   # down triangle
    return img


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def fmt(seconds):
    s = max(0, int(seconds + 0.999))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m:02d}:{sec:02d}"


# --------------------------------------------------------------------------- #
# Main app
# --------------------------------------------------------------------------- #
class App:
    def __init__(self):
        self.cfg = load_config()
        self.mode = "sit"
        self.remaining = self.duration("sit")
        self.running = False
        self.started = False
        self.last = time.monotonic()
        self.flash_on = False

        self.cmd_q = queue.Queue()   # lets the tray thread safely ask the Tk thread to do things
        self.tray = None
        self._tray_key = None
        self._tray_title = None
        self._scale_job = None
        self._last_len = 0
        self._level = 0              # 0 = full, 1 = compact, 2 = single line
        self._drag = None
        self._rs = None
        self._resizing = False
        self._overlay_shown = False

        self.root = tk.Tk()
        self.root.title("Sit / Stand")
        self.root.resizable(True, True)
        self.root.minsize(MIN_W, MIN_H)
        self.root.overrideredirect(bool(self.cfg["borderless"]))
        self.root.attributes("-topmost", bool(self.cfg["topmost"]))
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        try:
            self.root.geometry(self.cfg["geometry"] or "280x190")
        except tk.TclError:
            self.root.geometry("280x190")

        self.frame = tk.Frame(self.root)
        self.frame.pack(fill="both", expand=True)

        self.mode_lbl = tk.Label(self.frame, fg="white")
        self.time_lbl = tk.Label(self.frame, fg="white")
        self.status_lbl = tk.Label(self.frame, fg="white")
        self.btn_row = tk.Frame(self.frame)
        self.start_btn = self.make_btn("Start", self.toggle_run, width=7)
        self.make_btn("Reset", self.reset, width=6)
        self.make_btn("Skip", self.skip, width=6)
        self.make_btn("\u2699", self.open_settings, width=3)

        # Hover-only overlays for borderless mode: close button + resize grip
        self.close_lbl = tk.Label(self.frame, text="\u2715", font=("Segoe UI", 8, "bold"),
                                  fg="white", cursor="hand2", padx=3)
        self.grip_lbl = tk.Label(self.frame, text="\u25e2", font=("Segoe UI", 9),
                                 fg="white", cursor="size_nw_se")
        self.close_lbl.bind("<Button-1>", lambda e: self.on_close())
        self.grip_lbl.bind("<ButtonPress-1>", self.grip_press)
        self.grip_lbl.bind("<B1-Motion>", self.grip_move)
        self.grip_lbl.bind("<ButtonRelease-1>", self.grip_release)

        # Move (borderless), double-click compact, right-click menu
        for w in (self.frame, self.mode_lbl, self.time_lbl, self.status_lbl, self.btn_row):
            w.bind("<ButtonPress-1>", self.drag_start)
            w.bind("<B1-Motion>", self.drag_move)
            w.bind("<ButtonRelease-1>", self.drag_end)
            w.bind("<Double-Button-1>", lambda e: self.toggle_compact())
            w.bind("<Button-3>", self.popup_menu)

        self.frame.bind("<Configure>", self.on_resize)
        self.layout()
        self.refresh()
        self.start_tray()
        self.root.after(200, self.tick)
        self.root.after(120, self.poll_hover)

        if not TRAY_OK and not self.cfg["tray_warned"]:
            self.cfg["tray_warned"] = True
            save_config(self.cfg)
            self.root.after(500, lambda: messagebox.showinfo(
                "Tray icon unavailable",
                "The system tray icon needs two small packages:\n\n"
                "    pip install pystray pillow\n\n"
                "The timer works fine without them (this message only shows once)."))

    # ---- UI building ------------------------------------------------------ #
    def make_btn(self, text, cmd, width):
        b = tk.Button(self.btn_row, text=text, command=cmd, width=width,
                      relief="flat", bg="#ffffff", fg="#111111",
                      activebackground="#e5e7eb", font=("Segoe UI", 9, "bold"), cursor="hand2")
        b.pack(side="left", padx=3)
        return b

    def layout(self):
        """(Re)pack widgets for the current level. Bottom items first so the time gets the leftover space."""
        for w in (self.mode_lbl, self.time_lbl, self.status_lbl, self.btn_row):
            w.pack_forget()
        if self._level == 0:
            self.btn_row.pack(side="bottom", pady=(0, 8))
            self.status_lbl.pack(side="bottom")
            self.mode_lbl.pack(side="top", fill="x")
            self.time_lbl.pack(side="top", fill="both", expand=True)
        elif self._level == 1:
            self.mode_lbl.pack(side="top", fill="x")
            self.time_lbl.pack(side="top", fill="both", expand=True)
        else:
            self.time_lbl.pack(side="top", fill="both", expand=True)
        if self._overlay_shown:
            self.close_lbl.lift()
            self.grip_lbl.lift()

    def toggle_compact(self):
        self.cfg["compact"] = not self.cfg["compact"]
        save_config(self.cfg)
        self.apply_scale()

    # ---- Borderless / move / resize -------------------------------------- #
    def apply_borderless(self):
        on = bool(self.cfg["borderless"])
        was_visible = self.root.state() != "withdrawn"
        geo = self.root.geometry()
        self.root.withdraw()
        self.root.overrideredirect(on)
        self.root.geometry(geo)
        if was_visible:
            self.root.deiconify()
        self.root.attributes("-topmost", bool(self.cfg["topmost"]))
        if not on:
            self.set_overlays(False)

    def drag_start(self, e):
        if self.cfg["borderless"]:
            self._drag = (e.x_root - self.root.winfo_x(), e.y_root - self.root.winfo_y())

    def drag_move(self, e):
        if self.cfg["borderless"] and self._drag:
            self.root.geometry(f"+{e.x_root - self._drag[0]}+{e.y_root - self._drag[1]}")

    def drag_end(self, _e):
        if self._drag:
            self._drag = None
            self.remember_geometry()

    def grip_press(self, e):
        self._resizing = True
        self._rs = (e.x_root, e.y_root, self.root.winfo_width(), self.root.winfo_height())

    def grip_move(self, e):
        if not self._rs:
            return
        x0, y0, w0, h0 = self._rs
        w = max(MIN_W, w0 + e.x_root - x0)
        h = max(MIN_H, h0 + e.y_root - y0)
        self.root.geometry(f"{w}x{h}")

    def grip_release(self, _e):
        self._resizing = False
        self._rs = None
        self.remember_geometry()

    def set_overlays(self, show):
        if show == self._overlay_shown:
            return
        self._overlay_shown = show
        if show:
            self.close_lbl.place(relx=1.0, x=-2, y=2, anchor="ne")
            self.grip_lbl.place(relx=1.0, rely=1.0, anchor="se")
            self.close_lbl.lift()
            self.grip_lbl.lift()
        else:
            self.close_lbl.place_forget()
            self.grip_lbl.place_forget()

    def poll_hover(self):
        show = False
        if self.cfg["borderless"] and self.root.state() != "withdrawn":
            px, py = self.root.winfo_pointerxy()
            rx, ry = self.root.winfo_rootx(), self.root.winfo_rooty()
            w, h = self.root.winfo_width(), self.root.winfo_height()
            show = (rx <= px < rx + w and ry <= py < ry + h) or self._resizing
        self.set_overlays(show)
        self.root.after(120, self.poll_hover)

    # ---- Right-click menu -------------------------------------------------- #
    def popup_menu(self, e):
        m = tk.Menu(self.root, tearoff=0)
        run_label = "Pause" if self.running else ("Resume" if self.started else "Start")
        m.add_command(label=run_label, command=self.toggle_run)
        m.add_command(label=f"Reset {self.mode} timer", command=self.reset)
        m.add_command(label="Skip to other mode", command=self.skip)
        m.add_separator()

        compact_v = tk.BooleanVar(value=self.cfg["compact"])
        border_v = tk.BooleanVar(value=self.cfg["borderless"])
        top_v = tk.BooleanVar(value=self.cfg["topmost"])
        m._keep = (compact_v, border_v, top_v)   # keep variables alive while the menu exists

        def set_compact():
            self.cfg["compact"] = compact_v.get()
            save_config(self.cfg)
            self.apply_scale()

        def set_border():
            self.cfg["borderless"] = border_v.get()
            save_config(self.cfg)
            self.apply_borderless()

        def set_top():
            self.cfg["topmost"] = top_v.get()
            save_config(self.cfg)
            self.root.attributes("-topmost", self.cfg["topmost"])

        m.add_checkbutton(label="Compact mode", variable=compact_v, command=set_compact)
        m.add_checkbutton(label="Hide title bar", variable=border_v, command=set_border)
        m.add_checkbutton(label="Always on top", variable=top_v, command=set_top)
        m.add_separator()
        m.add_command(label="Settings...", command=self.open_settings)
        if self.tray:
            m.add_command(label="Hide to tray", command=self.toggle_window)
        m.add_command(label="Quit", command=self.quit_app)
        try:
            self.root.focus_force()
            m.tk_popup(e.x_root, e.y_root)
        finally:
            m.grab_release()

    # ---- Scaling ---------------------------------------------------------- #
    def on_resize(self, _event=None):
        if self._scale_job:
            self.root.after_cancel(self._scale_job)
        self._scale_job = self.root.after(30, self.apply_scale)

    def desired_level(self, w, h):
        if not self.cfg["compact"] and w >= FULL_W and h >= FULL_H:
            return 0
        return 2 if h < INLINE_H else 1

    def apply_scale(self):
        self._scale_job = None
        w, h = self.frame.winfo_width(), self.frame.winfo_height()
        if w < 20 or h < 10:
            return
        lvl = self.desired_level(w, h)
        if lvl != self._level:
            self._level = lvl
            self.layout()
            self.refresh()

        chars = max(5, len(self.time_lbl.cget("text")))
        if self._level == 2:
            t = (h - 6) / 1.3
        elif self._level == 1:
            t = (h - 6) / 2.0
        else:
            t = (h - 52 - 6) / 2.0          # leave room for status line + buttons
        t = min(t, (w - 10) / (chars * 0.60))
        t = max(8, int(t))
        self.time_lbl.configure(font=("Consolas", -t, "bold"))
        self.mode_lbl.configure(font=("Segoe UI", -max(8, int(t * 0.5)), "bold"))
        self.status_lbl.configure(font=("Segoe UI", -max(10, min(16, int(t * 0.22)))))
        self._last_len = chars

    # ---- State ------------------------------------------------------------ #
    def duration(self, mode):
        return max(1.0, float(self.cfg[f"{mode}_min"]) * 60)

    def color(self):
        return FLASH if self.flash_on else COLORS[self.mode]

    def refresh(self):
        c = self.color()
        for w in (self.frame, self.mode_lbl, self.time_lbl, self.status_lbl,
                  self.btn_row, self.close_lbl, self.grip_lbl):
            w.configure(bg=c)
        time_text = fmt(self.remaining)
        word = "SIT" if self.mode == "sit" else "STAND"
        shown = f"{word} {time_text}" if self._level == 2 else time_text
        self.mode_lbl.configure(text=word)
        self.time_lbl.configure(text=shown)
        if len(shown) != self._last_len and self._scale_job is None:
            self._scale_job = self.root.after(10, self.apply_scale)
        if not self.started:
            status = "Press Start"
        elif self.running:
            status = "Sit down" if self.mode == "sit" else "Stand up"
        else:
            status = "\u23f8 Paused"
        self.status_lbl.configure(text=status)
        self.start_btn.configure(text="Pause" if self.running else ("Resume" if self.started else "Start"))
        label = "Sit" if self.mode == "sit" else "Stand"
        self.root.title(f"{label} {time_text}")
        self.update_tray(label, time_text)

    def tick(self):
        self.drain_commands()
        now = time.monotonic()
        if self.running:
            self.remaining -= now - self.last
            if self.remaining <= 0:
                self.switch(alert=True)
        self.last = now
        self.refresh()
        self.root.after(200, self.tick)

    def toggle_run(self):
        self.running = not self.running
        self.started = True
        self.last = time.monotonic()
        self.refresh()

    def reset(self):
        """Reset the CURRENT timer (sit stays sit, stand stays stand).
        Running/paused state is left as it was."""
        self.remaining = self.duration(self.mode)
        self.last = time.monotonic()
        self.flash_on = False
        self.refresh()

    def skip(self):
        self.switch(alert=False)

    def switch(self, alert):
        self.mode = "stand" if self.mode == "sit" else "sit"
        self.remaining = self.duration(self.mode)
        self.last = time.monotonic()
        if alert:
            self.alert()

    # ---- Alerts ----------------------------------------------------------- #
    def alert(self):
        m = self.mode
        play_sound(self.cfg[f"{m}_sound"], self.cfg[f"{m}_wav"], self.cfg["repeats"])
        if self.cfg["notify"]:
            if m == "stand":
                show_toast("Time to STAND", f"Stand for {self.cfg['stand_min']:g} minutes.")
            else:
                show_toast("Time to SIT", f"Sit for {self.cfg['sit_min']:g} minutes.")
        # If the window is tucked away in the tray, leave it there (sound + toast do the job)
        if self.root.state() != "withdrawn":
            self.root.deiconify()
            self.root.lift()
        self.flash(8)

    def flash(self, n):
        if n <= 0:
            self.flash_on = False
            return
        self.flash_on = not self.flash_on
        self.root.after(350, lambda: self.flash(n - 1))

    # ---- Tray ------------------------------------------------------------- #
    def start_tray(self):
        if not TRAY_OK:
            return
        q = self.cmd_q

        def post(fn):
            return lambda icon=None, item=None: q.put(fn)

        menu = pystray.Menu(
            pystray.MenuItem("Show / Hide window", post(self.toggle_window), default=True),
            pystray.MenuItem(lambda item: "Pause" if self.running else ("Resume" if self.started else "Start"),
                             post(self.toggle_run)),
            pystray.MenuItem(lambda item: f"Reset {self.mode} timer", post(self.reset)),
            pystray.MenuItem("Skip to other mode", post(self.skip)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Settings...", post(self.show_settings_from_tray)),
            pystray.MenuItem("Quit", post(self.quit_app)),
        )
        try:
            self.tray = pystray.Icon(APP_NAME, make_tray_image(self.mode, False), "Sit / Stand Timer", menu)
            self.tray.run_detached()
        except Exception:
            self.tray = None

    def update_tray(self, label, time_text):
        if not self.tray:
            return
        active = self.running
        key = (self.mode, active)
        try:
            if key != self._tray_key:
                self.tray.icon = make_tray_image(self.mode, active)
                self._tray_key = key
            title = f"{label} - {time_text}" + ("" if active else " (paused)")
            if title != self._tray_title:
                self.tray.title = title
                self._tray_title = title
        except Exception:
            pass

    def drain_commands(self):
        try:
            while True:
                self.cmd_q.get_nowait()()
        except queue.Empty:
            pass

    def remember_geometry(self):
        if self.root.state() == "normal":
            self.cfg["geometry"] = self.root.geometry()
            save_config(self.cfg)

    def toggle_window(self):
        if self.root.state() in ("withdrawn", "iconic"):
            self.show_window()
        else:
            self.remember_geometry()
            self.root.withdraw()

    def show_window(self):
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def show_settings_from_tray(self):
        self.show_window()
        self.open_settings()

    # ---- Settings --------------------------------------------------------- #
    def open_settings(self):
        win = tk.Toplevel(self.root)
        win.title("Settings")
        win.resizable(False, False)
        win.transient(self.root)
        win.attributes("-topmost", True)
        pad = {"padx": 8, "pady": 5}

        sit_var = tk.StringVar(value=f"{self.cfg['sit_min']:g}")
        stand_var = tk.StringVar(value=f"{self.cfg['stand_min']:g}")
        ttk.Label(win, text="Sit duration (min)").grid(row=0, column=0, sticky="w", **pad)
        ttk.Spinbox(win, from_=0.1, to=480, increment=5, width=8, textvariable=sit_var).grid(row=0, column=1, **pad)
        ttk.Label(win, text="Stand duration (min)").grid(row=1, column=0, sticky="w", **pad)
        ttk.Spinbox(win, from_=0.1, to=480, increment=5, width=8, textvariable=stand_var).grid(row=1, column=1, **pad)

        ttk.Separator(win).grid(row=2, column=0, columnspan=4, sticky="ew", pady=4)

        vars_ = {}
        for i, (label, key) in enumerate((("Sound when time to SIT", "sit"),
                                          ("Sound when time to STAND", "stand"))):
            row = 3 + i * 2
            sv = tk.StringVar(value=self.cfg[f"{key}_sound"])
            wv = tk.StringVar(value=self.cfg[f"{key}_wav"])
            vars_[key] = (sv, wv)
            ttk.Label(win, text=label).grid(row=row, column=0, sticky="w", **pad)
            ttk.Combobox(win, textvariable=sv, values=ALL_SOUNDS, state="readonly",
                         width=22).grid(row=row, column=1, columnspan=2, **pad)
            ttk.Button(win, text="Test", width=6,
                       command=lambda s=sv, w=wv: play_sound(s.get(), w.get(), 1)).grid(row=row, column=3, **pad)

            def browse(s=sv, w=wv):
                p = filedialog.askopenfilename(parent=win, title="Choose a .wav file",
                                               filetypes=[("WAV audio", "*.wav")])
                if p:
                    w.set(p)
                    s.set(CUSTOM)

            ttk.Label(win, textvariable=wv, foreground="#666", width=30).grid(
                row=row + 1, column=0, columnspan=3, sticky="w", padx=8)
            ttk.Button(win, text="Browse .wav", command=browse).grid(row=row + 1, column=3, **pad)

        ttk.Separator(win).grid(row=7, column=0, columnspan=4, sticky="ew", pady=4)

        rep_var = tk.StringVar(value=str(self.cfg["repeats"]))
        ttk.Label(win, text="Repeat sound").grid(row=8, column=0, sticky="w", **pad)
        ttk.Spinbox(win, from_=1, to=10, width=8, textvariable=rep_var).grid(row=8, column=1, **pad)

        notify_var = tk.BooleanVar(value=self.cfg["notify"])
        top_var = tk.BooleanVar(value=self.cfg["topmost"])
        tray_var = tk.BooleanVar(value=self.cfg["close_to_tray"])
        border_var = tk.BooleanVar(value=self.cfg["borderless"])
        ttk.Checkbutton(win, text="Persistent Windows notification", variable=notify_var).grid(
            row=9, column=0, columnspan=3, sticky="w", **pad)
        ttk.Button(win, text="Test", width=6,
                   command=lambda: show_toast("Sit/Stand test", "This is what the alert looks like.")).grid(
            row=9, column=3, **pad)
        ttk.Checkbutton(win, text="Keep timer window on top", variable=top_var).grid(
            row=10, column=0, columnspan=3, sticky="w", **pad)
        tray_cb = ttk.Checkbutton(win, text="Close button minimizes to tray", variable=tray_var)
        tray_cb.grid(row=11, column=0, columnspan=3, sticky="w", **pad)
        if not TRAY_OK:
            tray_cb.state(["disabled"])
        ttk.Checkbutton(win, text="Hide title bar (drag to move, corner grip to resize)",
                        variable=border_var).grid(row=12, column=0, columnspan=4, sticky="w", **pad)

        def to_float(v, default):
            try:
                return max(0.1, float(v.get()))
            except ValueError:
                return default

        def apply():
            old_sit, old_stand = self.cfg["sit_min"], self.cfg["stand_min"]
            self.cfg["sit_min"] = to_float(sit_var, old_sit)
            self.cfg["stand_min"] = to_float(stand_var, old_stand)
            for key, (sv, wv) in vars_.items():
                self.cfg[f"{key}_sound"] = sv.get()
                self.cfg[f"{key}_wav"] = wv.get()
            try:
                self.cfg["repeats"] = max(1, min(10, int(float(rep_var.get()))))
            except ValueError:
                pass
            self.cfg["notify"] = bool(notify_var.get())
            self.cfg["topmost"] = bool(top_var.get())
            self.cfg["close_to_tray"] = bool(tray_var.get())
            border_changed = bool(border_var.get()) != bool(self.cfg["borderless"])
            self.cfg["borderless"] = bool(border_var.get())
            self.root.attributes("-topmost", self.cfg["topmost"])

            # Shift the running countdown by however much the current period changed
            old = old_sit if self.mode == "sit" else old_stand
            new = self.cfg[f"{self.mode}_min"]
            self.remaining = max(1.0, self.remaining + (new - old) * 60)
            save_config(self.cfg)
            win.destroy()
            if border_changed:
                self.apply_borderless()

        btns = ttk.Frame(win)
        btns.grid(row=13, column=0, columnspan=4, pady=10)
        ttk.Button(btns, text="Save", command=apply).pack(side="left", padx=6)
        ttk.Button(btns, text="Cancel", command=win.destroy).pack(side="left", padx=6)

    # ---- Lifecycle -------------------------------------------------------- #
    def on_close(self):
        if self.tray and self.cfg["close_to_tray"]:
            self.remember_geometry()
            self.root.withdraw()
        else:
            self.quit_app()

    def quit_app(self):
        self.remember_geometry()
        save_config(self.cfg)
        if self.tray:
            try:
                self.tray.stop()
            except Exception:
                pass
        self.root.destroy()

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    App().run()
