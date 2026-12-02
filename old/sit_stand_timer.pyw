"""
Sit/Stand Timer for Windows
---------------------------
* Small always-on-top window showing the countdown and whether to SIT or STAND
* Independent sit / stand durations
* Start / Pause, Reset, Skip
* Customizable sound for each change (tone presets, Windows system sounds, or your own .wav)
* Persistent Windows toast notification (stays until you dismiss it)

No third-party packages needed - just Python 3.8+ for Windows.
Double-click this file to run (the .pyw extension hides the console window).
Double-click the time display to toggle compact mode.
"""

import base64
import json
import os
import subprocess
import threading
import time
import tkinter as tk
from tkinter import filedialog, ttk

try:
    import winsound
except ImportError:  # not on Windows
    winsound = None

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
FLASH = "#dc2626"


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

        self.root = tk.Tk()
        self.root.title("Sit / Stand")
        self.root.resizable(False, False)
        self.root.attributes("-topmost", bool(self.cfg["topmost"]))
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

        self.frame = tk.Frame(self.root, padx=18, pady=10)
        self.frame.pack(fill="both", expand=True)

        self.mode_lbl = tk.Label(self.frame, font=("Segoe UI", 22, "bold"), fg="white")
        self.mode_lbl.pack()
        self.time_lbl = tk.Label(self.frame, font=("Consolas", 40, "bold"), fg="white")
        self.time_lbl.pack()
        self.status_lbl = tk.Label(self.frame, font=("Segoe UI", 10), fg="white")
        self.status_lbl.pack()
        for w in (self.time_lbl, self.mode_lbl):
            w.bind("<Double-Button-1>", lambda e: self.toggle_compact())

        self.btn_row = tk.Frame(self.frame)
        self.btn_row.pack(pady=(8, 0))
        self.start_btn = self.make_btn("Start", self.toggle_run, width=7)
        self.make_btn("Reset", self.reset, width=6)
        self.make_btn("Skip", self.skip, width=6)
        self.make_btn("\u2699", self.open_settings, width=3)

        self.apply_compact()
        self.refresh()
        self.root.after(200, self.tick)

    # ---- UI building ------------------------------------------------------ #
    def make_btn(self, text, cmd, width):
        b = tk.Button(self.btn_row, text=text, command=cmd, width=width,
                      relief="flat", bg="#ffffff", fg="#111111",
                      activebackground="#e5e7eb", font=("Segoe UI", 9, "bold"), cursor="hand2")
        b.pack(side="left", padx=3)
        return b

    def apply_compact(self):
        if self.cfg["compact"]:
            self.btn_row.pack_forget()
            self.status_lbl.pack_forget()
        else:
            self.status_lbl.pack()
            self.btn_row.pack(pady=(8, 0))

    def toggle_compact(self):
        self.cfg["compact"] = not self.cfg["compact"]
        save_config(self.cfg)
        self.apply_compact()

    # ---- State ------------------------------------------------------------ #
    def duration(self, mode):
        return max(1.0, float(self.cfg[f"{mode}_min"]) * 60)

    def color(self):
        return FLASH if self.flash_on else COLORS[self.mode]

    def refresh(self):
        c = self.color()
        for w in (self.frame, self.mode_lbl, self.time_lbl, self.status_lbl):
            w.configure(bg=c)
        self.btn_row.configure(bg=c)
        self.mode_lbl.configure(text="SIT" if self.mode == "sit" else "STAND")
        self.time_lbl.configure(text=fmt(self.remaining))
        if not self.started:
            status = "Press Start"
        elif self.running:
            status = "Sit down" if self.mode == "sit" else "Stand up"
        else:
            status = "\u23f8 Paused"
        self.status_lbl.configure(text=status)
        self.start_btn.configure(text="Pause" if self.running else ("Resume" if self.started else "Start"))
        self.root.title(f"{'Sit' if self.mode == 'sit' else 'Stand'} {fmt(self.remaining)}")

    def tick(self):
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
        """Back to the start of a sitting period, paused."""
        self.running = False
        self.started = False
        self.mode = "sit"
        self.remaining = self.duration("sit")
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
        sound = self.cfg[f"{m}_sound"]
        wav = self.cfg[f"{m}_wav"]
        play_sound(sound, wav, self.cfg["repeats"])
        if self.cfg["notify"]:
            if m == "stand":
                show_toast("Time to STAND", f"Stand for {self.cfg['stand_min']:g} minutes.")
            else:
                show_toast("Time to SIT", f"Sit for {self.cfg['sit_min']:g} minutes.")
        self.root.deiconify()
        self.root.lift()
        self.flash(8)

    def flash(self, n):
        if n <= 0:
            self.flash_on = False
            return
        self.flash_on = not self.flash_on
        self.root.after(350, lambda: self.flash(n - 1))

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
        ttk.Checkbutton(win, text="Persistent Windows notification", variable=notify_var).grid(
            row=9, column=0, columnspan=3, sticky="w", **pad)
        ttk.Button(win, text="Test", width=6,
                   command=lambda: show_toast("Sit/Stand test", "This is what the alert looks like.")).grid(
            row=9, column=3, **pad)
        ttk.Checkbutton(win, text="Keep timer window on top", variable=top_var).grid(
            row=10, column=0, columnspan=3, sticky="w", **pad)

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
            self.root.attributes("-topmost", self.cfg["topmost"])

            # Shift the running countdown by however much the current period changed
            old = old_sit if self.mode == "sit" else old_stand
            new = self.cfg[f"{self.mode}_min"]
            self.remaining = max(1.0, self.remaining + (new - old) * 60)
            save_config(self.cfg)
            win.destroy()

        btns = ttk.Frame(win)
        btns.grid(row=11, column=0, columnspan=4, pady=10)
        ttk.Button(btns, text="Save", command=apply).pack(side="left", padx=6)
        ttk.Button(btns, text="Cancel", command=win.destroy).pack(side="left", padx=6)

    # ---- Lifecycle -------------------------------------------------------- #
    def on_close(self):
        save_config(self.cfg)
        self.root.destroy()

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    App().run()
