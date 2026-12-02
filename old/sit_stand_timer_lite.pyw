"""
Sit/Stand Timer (lean version)

    pip install pystray pillow      # optional: only needed for the tray icon

Double-click the timer = pause / resume.   Right-click = every other control.
Drag anywhere to move; drag the corner grip to resize (title bar is hidden by default).
"""
import base64, json, os, queue, subprocess, threading, time
import tkinter as tk
from tkinter import filedialog, ttk

try:
    import winsound
except ImportError:
    winsound = None
try:
    import pystray
    from PIL import Image, ImageDraw
except ImportError:
    pystray = None

CONFIG = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "SitStandTimer", "config.json")
DEFAULTS = dict(sit_min=45.0, stand_min=15.0, sit_sound="Falling chime", stand_sound="Rising chime",
                sit_wav="", stand_wav="", notify=True, topmost=True, borderless=True, geometry="220x70")
TONES = {  # (Hz, ms)
    "Rising chime": [(659, 150), (784, 150), (988, 300)],
    "Falling chime": [(988, 150), (784, 150), (659, 300)],
    "Double beep": [(1000, 180), (1000, 180)],
    "Alarm": [(880, 200), (660, 200), (880, 200), (660, 200)],
    "Silent": [],
}
CUSTOM = "Custom .wav"
COLORS = {"sit": "#2563eb", "stand": "#16a34a"}


def play(choice, wav=""):
    if not winsound:
        return
    def run():
        for hz, ms in TONES.get(choice, []):
            try:
                winsound.Beep(hz, ms)
            except RuntimeError:
                pass
        if choice == CUSTOM and os.path.isfile(wav):
            winsound.PlaySound(wav, winsound.SND_FILENAME)
    threading.Thread(target=run, daemon=True).start()


def toast(title, msg):
    """Windows toast that stays on screen until dismissed (scenario="reminder")."""
    if os.name != "nt":
        return
    esc = lambda s: s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    xml = ('<toast scenario="reminder"><visual><binding template="ToastGeneric">'
           f"<text>{esc(title)}</text><text>{esc(msg)}</text></binding></visual>"
           '<actions><action content="Dismiss" arguments="x" activationType="system"/></actions>'
           '<audio silent="true"/></toast>')
    ps = ("[Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime]|Out-Null\n"
          "[Windows.Data.Xml.Dom.XmlDocument,Windows.Data.Xml.Dom.XmlDocument,ContentType=WindowsRuntime]|Out-Null\n"
          f"$x=New-Object Windows.Data.Xml.Dom.XmlDocument;$x.LoadXml('{xml}')\n"
          "$t=[Windows.UI.Notifications.ToastNotification]::new($x);$t.Tag='sitstand'\n"
          "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("
          "'{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe').Show($t)")
    enc = base64.b64encode(ps.encode("utf-16-le")).decode()
    threading.Thread(target=lambda: subprocess.run(
        ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-EncodedCommand", enc],
        creationflags=0x08000000, timeout=20), daemon=True).start()


def tray_image(mode, active):
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((2, 2, 62, 62), fill=COLORS[mode] if active else "#6b7280")
    d.polygon([(32, 14), (50, 44), (14, 44)] if mode == "stand" else [(14, 20), (50, 20), (32, 50)], fill="white")
    return img


def fmt(s):
    s = max(0, int(s + 0.999))
    h, r = divmod(s, 3600)
    return f"{h}:{r // 60:02d}:{r % 60:02d}" if h else f"{r // 60:02d}:{r % 60:02d}"


class App:
    def __init__(self):
        try:
            with open(CONFIG, encoding="utf-8") as f:
                saved = json.load(f)
        except (OSError, ValueError):
            saved = {}
        self.cfg = dict(DEFAULTS, **saved)
        self.mode, self.running = "sit", False
        self.remaining = self.dur()
        self.last, self.q, self.tray, self.drag, self.n = time.monotonic(), queue.Queue(), None, None, 0

        r = self.root = tk.Tk()
        r.minsize(70, 26)
        r.overrideredirect(self.cfg["borderless"])
        r.attributes("-topmost", self.cfg["topmost"])
        r.geometry(self.cfg["geometry"])
        r.protocol("WM_DELETE_WINDOW", self.close)

        self.label = tk.Label(r, fg="white")
        self.label.pack(fill="both", expand=True)
        self.grip = tk.Label(r, text="\u25e2", fg="white", cursor="size_nw_se", font=("Segoe UI", 8))
        self.label.bind("<Configure>", lambda e: self.rescale())
        self.label.bind("<ButtonPress-1>", lambda e: setattr(self, "drag", (e.x_root - r.winfo_x(), e.y_root - r.winfo_y())))
        self.label.bind("<B1-Motion>", self.move)
        self.label.bind("<Double-Button-1>", lambda e: self.toggle())
        self.label.bind("<Button-3>", self.menu)
        self.grip.bind("<ButtonPress-1>", lambda e: setattr(self, "rs", (e.x_root, e.y_root, r.winfo_width(), r.winfo_height())))
        self.grip.bind("<B1-Motion>", self.resize)
        self.show_grip()

        if pystray:
            post = lambda fn: (lambda icon=None, item=None: self.q.put(fn))
            m = pystray.Menu(
                pystray.MenuItem("Show / Hide", post(self.toggle_window), default=True),
                pystray.MenuItem(lambda i: "Pause" if self.running else "Start / Resume", post(self.toggle)),
                pystray.MenuItem(lambda i: f"Reset {self.mode} timer", post(self.reset)),
                pystray.MenuItem("Skip to other mode", post(self.skip)),
                pystray.MenuItem("Settings...", post(self.settings)),
                pystray.MenuItem("Quit", post(self.quit)))
            self.tray = pystray.Icon("SitStand", tray_image("sit", False), "Sit / Stand", m)
            self.tray.run_detached()

        self.refresh()
        r.after(200, self.tick)

    # ---- timer logic --------------------------------------------------- #
    def dur(self, mode=None):
        return max(1.0, float(self.cfg[f"{mode or self.mode}_min"]) * 60)

    def tick(self):
        try:
            while True:
                self.q.get_nowait()()
        except queue.Empty:
            pass
        now = time.monotonic()
        if self.running:
            self.remaining -= now - self.last
            if self.remaining <= 0:
                self.switch(alert=True)
        self.last = now
        self.refresh()
        self.root.after(200, self.tick)

    def toggle(self):
        self.running = not self.running
        self.last = time.monotonic()

    def reset(self):
        """Reset the CURRENT timer; sit stays sit, stand stays stand."""
        self.remaining = self.dur()
        self.last = time.monotonic()

    def skip(self):
        self.switch(alert=False)

    def switch(self, alert):
        self.mode = "stand" if self.mode == "sit" else "sit"
        self.remaining, self.last = self.dur(), time.monotonic()
        if alert:
            play(self.cfg[f"{self.mode}_sound"], self.cfg[f"{self.mode}_wav"])
            if self.cfg["notify"]:
                toast(f"Time to {self.mode.upper()}", f"{self.mode.capitalize()} for {self.cfg[self.mode + '_min']:g} minutes.")
            if self.root.state() != "withdrawn":
                self.root.deiconify()
                self.root.lift()

    # ---- display ------------------------------------------------------- #
    def refresh(self):
        text = f"{self.mode.upper()} {fmt(self.remaining)}" + ("" if self.running else " \u23f8")
        color = COLORS[self.mode]
        self.label.configure(text=text, bg=color)
        self.grip.configure(bg=color)
        self.root.title(text)
        if len(text) != self.n:
            self.n = len(text)
            self.rescale()
        if self.tray:
            key = (self.mode, self.running)
            if key != getattr(self, "_k", None):
                self._k = key
                self.tray.icon = tray_image(*key)
            if text != getattr(self, "_t", None):
                self._t = text
                self.tray.title = text

    def rescale(self):
        w, h = self.label.winfo_width(), self.label.winfo_height()
        size = max(8, int(min((h - 4) / 1.3, (w - 8) / (max(self.n, 9) * 0.6))))
        self.label.configure(font=("Consolas", -size, "bold"))

    # ---- move / resize / borderless ------------------------------------ #
    def move(self, e):
        if self.cfg["borderless"] and self.drag:
            self.root.geometry(f"+{e.x_root - self.drag[0]}+{e.y_root - self.drag[1]}")

    def resize(self, e):
        x0, y0, w0, h0 = self.rs
        self.root.geometry(f"{max(70, w0 + e.x_root - x0)}x{max(26, h0 + e.y_root - y0)}")

    def show_grip(self):
        if self.cfg["borderless"]:
            self.grip.place(relx=1, rely=1, anchor="se")
        else:
            self.grip.place_forget()

    def apply_border(self):
        geo = self.root.geometry()
        self.root.withdraw()
        self.root.overrideredirect(self.cfg["borderless"])
        self.root.geometry(geo)
        self.root.deiconify()
        self.root.attributes("-topmost", self.cfg["topmost"])
        self.show_grip()

    # ---- menus / settings ---------------------------------------------- #
    def menu(self, e):
        m = tk.Menu(self.root, tearoff=0)
        m.add_command(label="Pause" if self.running else "Start / Resume", command=self.toggle)
        m.add_command(label=f"Reset {self.mode} timer", command=self.reset)
        m.add_command(label="Skip to other mode", command=self.skip)
        m.add_separator()
        m.add_command(label="Settings...", command=self.settings)
        if self.tray:
            m.add_command(label="Hide to tray", command=self.toggle_window)
        m.add_command(label="Quit", command=self.quit)
        self.root.focus_force()
        try:
            m.tk_popup(e.x_root, e.y_root)
        finally:
            m.grab_release()

    def settings(self):
        win = tk.Toplevel(self.root)
        win.title("Settings")
        win.attributes("-topmost", True)
        v = {k: tk.StringVar(value=str(self.cfg[k])) for k in
             ("sit_min", "stand_min", "sit_sound", "stand_sound", "sit_wav", "stand_wav")}
        b = {k: tk.BooleanVar(value=self.cfg[k]) for k in ("notify", "topmost", "borderless")}
        pad = dict(padx=6, pady=4)

        for i, (label, k) in enumerate((("Sit minutes", "sit_min"), ("Stand minutes", "stand_min"))):
            ttk.Label(win, text=label).grid(row=i, column=0, sticky="w", **pad)
            ttk.Spinbox(win, from_=0.1, to=480, increment=5, width=8, textvariable=v[k]).grid(row=i, column=1, **pad)

        def browse(k):
            p = filedialog.askopenfilename(parent=win, filetypes=[("WAV audio", "*.wav")])
            if p:
                v[k + "_wav"].set(p)
                v[k + "_sound"].set(CUSTOM)

        for i, (label, k) in enumerate((("Sound: time to sit", "sit"), ("Sound: time to stand", "stand")), start=2):
            ttk.Label(win, text=label).grid(row=i, column=0, sticky="w", **pad)
            ttk.Combobox(win, textvariable=v[k + "_sound"], values=list(TONES) + [CUSTOM],
                         state="readonly", width=16).grid(row=i, column=1, **pad)
            ttk.Button(win, text="Test", width=5,
                       command=lambda k=k: play(v[k + "_sound"].get(), v[k + "_wav"].get())).grid(row=i, column=2, **pad)
            ttk.Button(win, text=".wav...", width=7, command=lambda k=k: browse(k)).grid(row=i, column=3, **pad)

        for i, (label, k) in enumerate((("Persistent Windows notification", "notify"),
                                        ("Always on top", "topmost"),
                                        ("Hide title bar", "borderless")), start=4):
            ttk.Checkbutton(win, text=label, variable=b[k]).grid(row=i, column=0, columnspan=3, sticky="w", **pad)

        def save():
            old = self.cfg[f"{self.mode}_min"]
            for k in ("sit_min", "stand_min"):
                try:
                    self.cfg[k] = max(0.1, float(v[k].get()))
                except ValueError:
                    pass
            for k in ("sit_sound", "stand_sound", "sit_wav", "stand_wav"):
                self.cfg[k] = v[k].get()
            border_changed = b["borderless"].get() != self.cfg["borderless"]
            for k in b:
                self.cfg[k] = b[k].get()
            # keep the running countdown in step with a changed duration
            self.remaining = max(1.0, self.remaining + (self.cfg[f"{self.mode}_min"] - old) * 60)
            self.root.attributes("-topmost", self.cfg["topmost"])
            self.save()
            win.destroy()
            if border_changed:
                self.apply_border()

        ttk.Button(win, text="Save", command=save).grid(row=7, column=0, columnspan=4, pady=10)

    # ---- lifecycle ------------------------------------------------------ #
    def save(self):
        if self.root.state() == "normal":
            self.cfg["geometry"] = self.root.geometry()
        try:
            os.makedirs(os.path.dirname(CONFIG), exist_ok=True)
            with open(CONFIG, "w", encoding="utf-8") as f:
                json.dump(self.cfg, f, indent=2)
        except OSError:
            pass

    def toggle_window(self):
        if self.root.state() == "normal":
            self.save()
            self.root.withdraw()
        else:
            self.root.deiconify()
            self.root.lift()

    def close(self):
        self.toggle_window() if self.tray else self.quit()

    def quit(self):
        self.save()
        if self.tray:
            self.tray.stop()
        self.root.destroy()


if __name__ == "__main__":
    App().root.mainloop()
