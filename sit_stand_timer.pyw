"""
Sit/Stand Timer for Windows
===========================

A small desk-health timer that alternates between a SIT period and a STAND
period, and alerts you every time it is time to switch.

Features
--------
* Tiny, resizable, always-on-top window; the text scales to whatever size you
  make it.
* Optional borderless mode (no title bar): drag anywhere to move the window,
  drag the corner grip to resize it.
* The window automatically simplifies as it shrinks:
      full layout -> compact layout -> single line ("SIT 12:34").
* System tray icon (shows sit/stand + paused state, tooltip with the time,
  right-click menu).
* Independent sit and stand durations.
* Start / Pause, Reset (resets the CURRENT timer), Skip.
* Optional "auto-start" setting: when turned off, the timer switches modes at
  the end of a period but waits for you to start the next one yourself.
* Customizable sound for each change (tone presets, Windows system sounds, or
  your own .wav file).
* Persistent Windows toast notification (stays on screen until dismissed).
* Appears in the taskbar and Alt+Tab even with the title bar hidden, and has
  keyboard shortcuts (see Tips) so you can always pause or quit it.
* Statistics: records sit/stand history (see below), export/import as CSV.
* Only one copy can run at a time (a system-wide lock; no admin rights needed).
* Self-rescue: if you unplug a monitor / undock your laptop and the window is
  left on a screen that no longer exists, it moves itself back into view.

Privacy: nothing is written to disk unless you allow it
--------------------------------------------------------
By default this program does NOT create or save any files. Your settings last
only until you close it. If you turn on "Allow app to write data to APPDATA"
in Settings, the program creates a config file at
    %APPDATA%\\SitStandTimer\\config.json
which records that permission and saves your preferences. Turning the option
off again deletes that file (and the error log) after asking you to confirm.

Statistics
----------
While the timer runs it keeps a history of how long you sit and stand (shown
in the Statistics window: right-click the timer > Statistics..., or press T).
Time is recorded to the second and shown in minutes. Paused / not-started /
waiting / computer-asleep time is recorded as "gray" and never counted as
sitting or standing. This history follows the same privacy rule as settings:
it is kept in memory only (lost when you close the app) unless you allow the
app to write data, in which case it is saved to
    %APPDATA%\\SitStandTimer\\stats.db
You can export/import it as CSV and delete it from the Statistics window's
Data menu. Recording can be switched off in Settings.

Only one copy of the app can run at a time (otherwise time would be counted
twice). Starting a second copy does nothing except bring the first one forward.

Two files: this program needs sit_stand_stats.py in the SAME folder.

Setup (one time, only needed for the tray icon)
-----------------------------------------------
    pip install pystray pillow
Without those two packages the timer still works, just with no tray icon.

Running it
----------
Double-click this file. The ".pyw" extension tells Windows to run it without
opening a console window.

Tips
----
* Right-click anywhere on the timer for a menu with every control.
* Double-click the time to toggle compact mode.
* In borderless mode, hover over the window to reveal the close (x) button and
  the resize grip.
* Keyboard shortcuts (the timer window must be focused, e.g. after Alt+Tab):
      Space = start / pause / resume      R = reset the current timer
      S = skip to the other mode          Home = reset window position
      T = statistics                      Ctrl+Q = quit

How the file is organised
-------------------------
1. Imports and optional dependencies
2. Constants and default settings
3. Standalone helper functions
   (config, sound, toast notification, tray image, time formatting)
4. The App class, which owns the window, the timer state, the tray icon and
   the settings dialog
5. A tiny entry point at the bottom that creates App and starts it
"""

# --------------------------------------------------------------------------- #
# Imports
# --------------------------------------------------------------------------- #
import base64        # encodes the PowerShell script we send for the toast notification
import json          # reads/writes the settings file
import os            # file paths, environment variables, OS detection
import queue         # thread-safe hand-off from the tray thread to the Tk thread
import re            # parses the saved window geometry string
import subprocess    # launches PowerShell (for the toast notification)
import sys           # access to the exception currently being handled
import threading     # runs sounds / notifications without freezing the window
import time          # monotonic clock for accurate timing
import traceback     # formats errors for the error log
import tkinter as tk
from tkinter import filedialog, messagebox, ttk   # file picker, popup message, themed widgets

# The statistics data layer lives in a separate file that must sit next to this
# one. If it's missing the timer still works; only statistics are unavailable.
try:
    import sit_stand_stats as stats
except ImportError:
    stats = None

# winsound ships with Python on Windows only. If we're not on Windows (or it's
# missing for any reason) we set it to None and every sound call quietly does
# nothing instead of crashing.
try:
    import winsound
except ImportError:  # not on Windows
    winsound = None

# pystray (tray icon) and Pillow (draws the icon image) are third-party packages.
# They're optional: TRAY_OK records whether they were importable, and the rest
# of the program checks this flag before touching the tray.
try:
    import pystray
    from PIL import Image, ImageDraw
    TRAY_OK = True
except ImportError:
    TRAY_OK = False

# --------------------------------------------------------------------------- #
# Sharp text on high-DPI screens
# --------------------------------------------------------------------------- #
# If Windows display scaling is above 100% (125%, 150%, ...) and a program
# doesn't declare that it understands scaling, Windows renders it at 100% and
# then stretches the picture, which makes text look fuzzy. Declaring the
# process "DPI aware" BEFORE the first window is created makes Windows hand
# us the real pixels, so text is drawn crisply at the true screen resolution.
# (1 = system DPI aware: sharp on the main display, and the most reliable
# setting for Tk. SetProcessDPIAware is the older fallback for old Windows.)
if os.name == "nt":
    try:
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

# --------------------------------------------------------------------------- #
# Constants and defaults
# --------------------------------------------------------------------------- #
APP_NAME = "SitStandTimer"

# If the user allows it, settings live in %APPDATA%\SitStandTimer\config.json.
# Keeping them outside the script means they survive edits to the script and
# rebuilds of an .exe. Nothing is written there unless the user opts in.
CONFIG_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), APP_NAME)
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")
# Any crash is written here, because a .pyw program has no console to show errors in.
LOG_PATH = os.path.join(CONFIG_DIR, "error.log")
# The statistics database. Only ever created on disk if the user allows writing data.
STATS_PATH = os.path.join(CONFIG_DIR, "stats.db")

# Every setting and its default value. load_config() starts from this dict and
# overlays whatever was saved, so newly added settings always have a sane value
# even when an older config file is loaded.
DEFAULTS = {
    "allow_write": False,             # permission to save files to APPDATA (OFF until the user opts in)
    "sit_min": 45.0,                  # length of a sitting period, in minutes
    "stand_min": 15.0,                # length of a standing period, in minutes
    "sit_sound": "Falling chime",     # sound played when it's time to SIT
    "stand_sound": "Rising chime",    # sound played when it's time to STAND
    "sit_wav": "",                    # path of the custom .wav for "time to sit"
    "stand_wav": "",                  # path of the custom .wav for "time to stand"
    "repeats": 2,                     # how many times the alert sound repeats
    "notify": True,                   # show the persistent Windows toast?
    "auto_start": True,               # after a switch, start the next period automatically?
                                      # (False = switch modes, then wait for you to press Start)
    "record_stats": True,             # record sit/stand history for the Statistics window?
    "clock_24h": False,               # show clock times in statistics as 24-hour instead of 12-hour?
    "topmost": True,                  # keep the timer above other windows?
    "compact": False,                 # force the compact layout?
    "borderless": True,               # hide the title bar?
    "close_to_tray": True,            # does the window's close button hide it to the tray?
    "geometry": "",                   # remembered window size/position, e.g. "280x190+100+100"
}

# Tone presets for winsound.Beep. Each is a list of (frequency in Hz, duration
# in milliseconds) pairs played in order. A frequency of 0 means "silence for
# that many milliseconds" (used to create gaps between beeps).
BEEP_PRESETS = {
    "Rising chime": [(659, 150), (784, 150), (988, 300)],
    "Falling chime": [(988, 150), (784, 150), (659, 300)],
    "Double beep": [(1000, 180), (0, 100), (1000, 180)],
    "Triple beep": [(900, 150), (0, 80), (900, 150), (0, 80), (900, 150)],
    "Alarm": [(880, 200), (660, 200), (880, 200), (660, 200)],
    "Soft ping": [(1250, 120)],
}

# Friendly name -> built-in Windows sound alias understood by winsound.PlaySound.
SYSTEM_SOUNDS = {
    "Windows Asterisk": "SystemAsterisk",
    "Windows Exclamation": "SystemExclamation",
    "Windows Hand": "SystemHand",
    "Windows Question": "SystemQuestion",
    "Windows Exit": "SystemExit",
}

# Two special entries in the sound drop-down that aren't presets/aliases.
CUSTOM = "Custom WAV file..."   # means "use the .wav path stored in the config"
SILENT = "None (silent)"        # means "play nothing"

# Everything shown in the sound drop-downs, in display order.
ALL_SOUNDS = list(BEEP_PRESETS) + list(SYSTEM_SOUNDS) + [CUSTOM, SILENT]

# Background color for each mode. Colors make the mode readable at a glance
# even when the window is too small to show much text.
COLORS = {"sit": "#2563eb", "stand": "#16a34a"}   # blue for sit, green for stand
PAUSED_GRAY = "#6b7280"    # tray-icon color while the timer is paused
FLASH = "#dc2626"          # red flash when it's time to switch

# Window size thresholds that control which layout is used. These are written
# for a 96-DPI screen and are multiplied by App.px() to match your real display.
MIN_W, MIN_H = 70, 26          # smallest the window is allowed to be
FULL_W, FULL_H = 230, 125      # need at least this much to show buttons + status
INLINE_H = 75                  # shorter than this -> single "SIT 12:34" line

# Normally about 0.2 seconds pass between timer ticks. If the real-world clock
# jumps forward by more than this many seconds between two ticks, the computer
# was asleep (or frozen). That time is recorded as gray and the countdown does
# not advance during it.
SLEEP_GAP_SECS = 30


# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #
# Master switch for EVERYTHING that writes to disk (config file, error log, and
# the statistics feature later on). It starts False. It only becomes True when
# load_config() finds a config file in which the user previously gave
# permission, or when the user ticks the permission box in Settings.
WRITE_ALLOWED = False


def set_write_allowed(flag):
    """Turn the disk-writing master switch on or off."""
    global WRITE_ALLOWED
    WRITE_ALLOWED = bool(flag)


def load_config():
    """Return the settings dict.

    The default is the built-in DEFAULTS. Saved settings are only used if a
    config file exists AND it records that the user gave permission
    ("allow_write": true). Anything else (no file, an old file from before the
    permission option existed, a corrupt file) means: run with defaults and
    write nothing. Reading never creates or changes any file.
    """
    cfg = dict(DEFAULTS)                      # copy so DEFAULTS itself is never modified
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            saved = json.load(f)
        if isinstance(saved, dict) and saved.get("allow_write") is True:
            cfg.update(saved)                 # saved values win over defaults
            set_write_allowed(True)           # permission was granted in an earlier session
    except (OSError, ValueError):             # missing file, bad permissions, or invalid JSON
        pass
    return cfg


def save_config(cfg):
    """Write the settings dict to disk as pretty-printed JSON, IF the user allowed it.

    When permission hasn't been granted this does nothing at all, so it is safe
    to call from anywhere (the rest of the program doesn't need to check).
    Failures (read-only disk, etc.) are silently ignored: losing a setting is
    far less bad than crashing a background timer.
    """
    if not WRITE_ALLOWED:
        return
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)   # create the folder on first save
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
    except OSError:
        pass


def delete_saved_data():
    """Delete everything this program has saved: config file, error log, statistics database, and the folder.

    Used when the user withdraws permission. The folder is only removed if it
    is empty, so we never delete anything we didn't create.
    """
    for path in (CONFIG_PATH, LOG_PATH, STATS_PATH, STATS_PATH + "-journal"):
        try:
            os.remove(path)
        except OSError:                       # already gone, or can't be removed
            pass
    try:
        os.rmdir(CONFIG_DIR)                  # only succeeds on an empty folder
    except OSError:
        pass


def log_error(exc_info=None):
    """Append an error (and a timestamp) to error.log next to the config file.

    A .pyw program runs with no console window, so without this a crash would
    just look like "nothing happened". exc_info is a (type, value, traceback)
    tuple; if omitted, the exception currently being handled is used.

    Like everything else that writes to disk, this does nothing unless the user
    has allowed the app to write data.
    """
    if not WRITE_ALLOWED:
        return
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S") + "\n")
            f.write("".join(traceback.format_exception(*(exc_info or sys.exc_info()))) + "\n")
    except OSError:
        pass


# --------------------------------------------------------------------------- #
# Sound
# --------------------------------------------------------------------------- #
def play_sound(choice, wav="", repeats=1):
    """Play the chosen alert sound without blocking the window.

    choice  -- a key of BEEP_PRESETS, a key of SYSTEM_SOUNDS, CUSTOM or SILENT
    wav     -- path to a .wav file (only used when choice is CUSTOM)
    repeats -- how many times to play the whole sound

    winsound.Beep and PlaySound (in synchronous mode) block until the sound
    finishes, which would freeze the UI, so all the playing happens in a
    background "daemon" thread (one that won't keep the program alive on exit).
    """
    if winsound is None or choice == SILENT:
        return

    def run():
        # This inner function is what the background thread executes.
        for _ in range(max(1, int(repeats))):
            if choice in BEEP_PRESETS:
                # Play each (frequency, duration) pair in turn.
                for freq, dur in BEEP_PRESETS[choice]:
                    if freq <= 0:
                        time.sleep(dur / 1000)       # a "rest" in the melody
                    else:
                        try:
                            winsound.Beep(freq, dur)
                        except RuntimeError:         # e.g. no usable audio device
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
            time.sleep(0.3)                          # short gap between repeats

    threading.Thread(target=run, daemon=True).start()


# --------------------------------------------------------------------------- #
# Persistent Windows toast (scenario="reminder" stays on screen until dismissed)
# --------------------------------------------------------------------------- #
def show_toast(title, message):
    """Show a Windows toast notification that stays until the user dismisses it.

    How it works: Python has no built-in way to create Windows toasts, but
    PowerShell can talk to the Windows notification API. So we build a small
    PowerShell script, encode it, and run it in a hidden background process.

    The key to "persistent" is scenario="reminder" in the toast XML: Windows
    keeps reminder toasts on screen (instead of fading them after a few
    seconds) until you click Dismiss.

    Notes:
    * Does nothing on non-Windows systems.
    * Windows' Focus Assist / Do Not Disturb can still suppress toasts.
    * We borrow PowerShell's app identity ($app below) because toasts must
      come from a registered app, and this avoids registering our own.
    """
    if os.name != "nt":      # "nt" is how Python names Windows
        return

    def xml_escape(s):
        """Escape characters that would break the toast's XML."""
        return (s.replace("&", "&amp;").replace("<", "&lt;")
                 .replace(">", "&gt;").replace('"', "&quot;"))

    # The toast layout, written in the XML format Windows expects.
    # - scenario="reminder": stay on screen until dismissed
    # - <audio silent="true">: we play our own sound, so mute Windows' default one
    # - the Dismiss action gives the toast a button that closes it
    # The final .replace doubles any single quotes because the XML is about to be
    # placed inside a single-quoted PowerShell string.
    xml = (
        '<toast scenario="reminder" duration="long">'
        '<visual><binding template="ToastGeneric">'
        f"<text>{xml_escape(title)}</text><text>{xml_escape(message)}</text>"
        "</binding></visual>"
        '<actions><action content="Dismiss" arguments="dismiss" activationType="system"/></actions>'
        '<audio silent="true"/>'
        "</toast>"
    ).replace("'", "''")

    # The PowerShell script: load the Windows notification classes, parse our
    # XML, tag the toast (a new toast with the same tag replaces the old one so
    # they don't pile up), and show it.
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
    # -EncodedCommand expects the script as base64 of UTF-16-LE text. Encoding it
    # this way avoids every quoting/escaping headache of passing it on the command line.
    encoded = base64.b64encode(ps.encode("utf-16-le")).decode("ascii")

    def run():
        """Run PowerShell (hidden) in a background thread so the UI never waits on it."""
        try:
            subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
                 "-EncodedCommand", encoded],
                creationflags=0x08000000,  # CREATE_NO_WINDOW: don't flash a console window
                timeout=20,
            )
        except Exception:                 # PowerShell missing, timed out, etc. - not worth crashing over
            pass

    threading.Thread(target=run, daemon=True).start()


# --------------------------------------------------------------------------- #
# Tray icon image
# --------------------------------------------------------------------------- #
def make_tray_image(mode, active):
    """Draw and return the 64x64 tray icon for the given state.

    mode   -- "sit" or "stand"
    active -- True while the timer is running, False while paused

    The icon is a colored circle with a white triangle: a downward triangle for
    sit, an upward one for stand. The circle is the mode's color while running
    and gray while paused. (Triangles are drawn as shapes so we don't depend on
    any font being installed.)
    """
    color = COLORS[mode] if active else PAUSED_GRAY
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))      # fully transparent canvas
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
    """Format a number of seconds as "MM:SS", or "H:MM:SS" once it reaches an hour.

    The 0.999 rounds partial seconds UP, so a countdown shows 00:01 until it
    truly hits zero rather than showing 00:00 for a whole second early.
    """
    s = max(0, int(seconds + 0.999))
    h, rem = divmod(s, 3600)          # hours, and the seconds left over
    m, sec = divmod(rem, 60)          # minutes and seconds
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m:02d}:{sec:02d}"


# --------------------------------------------------------------------------- #
# Only one copy at a time
# --------------------------------------------------------------------------- #
# Two copies running together would both record statistics (counting the same
# minute twice) and both fire alerts. So the first copy takes a "named mutex": a
# tiny in-memory marker object that Windows keeps for us, visible to every
# program the same user runs. A second copy tries to create the same name,
# discovers it already exists, and exits. No files are written, and no
# administrator rights are needed (it's the "Local" namespace, per user session).
# Windows removes the mutex automatically when the program exits or crashes, so
# it can never get "stuck".
#
# Besides the mutex there's a named "event" the second copy fires on its way out;
# the first copy notices it and brings its window to the front.
_instance = {}       # keeps the Windows handles alive for as long as the program runs


def acquire_single_instance():
    """Return True if this is the only copy running (and claim that spot), else False.

    When it returns False, the already-running copy has been asked to come to
    the front and this copy should exit quietly. On non-Windows systems, or if
    anything about the check fails, it returns True so the app still starts.
    """
    if os.name != "nt":
        return True
    try:
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
        k32.CreateMutexW.restype = ctypes.c_void_p
        k32.CreateEventW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_wchar_p]
        k32.CreateEventW.restype = ctypes.c_void_p
        k32.SetEvent.argtypes = [ctypes.c_void_p]
        k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        k32.WaitForSingleObject.restype = ctypes.c_uint32
        mutex = k32.CreateMutexW(None, False, "Local\\SitStandTimer.SingleInstance")
        if not mutex:
            return True                                  # couldn't create it: don't block startup
        already_running = ctypes.get_last_error() == 183  # 183 = ERROR_ALREADY_EXISTS
        event = k32.CreateEventW(None, False, False, "Local\\SitStandTimer.ShowWindow")
        if already_running:
            if event:
                k32.SetEvent(event)                      # tell the first copy to come forward
            return False
        _instance.update(k32=k32, mutex=mutex, event=event)
        return True
    except Exception:
        return True


def show_requested():
    """Return True (once) if another copy was started and asked this one to come forward."""
    event = _instance.get("event")
    if not event:
        return False
    try:
        return _instance["k32"].WaitForSingleObject(event, 0) == 0   # 0 = signalled
    except Exception:
        return False


# --------------------------------------------------------------------------- #
# Main app
# --------------------------------------------------------------------------- #
class App:
    """The whole application: window, timer logic, tray icon and settings.

    Big-picture flow
    ----------------
    * __init__ builds the window and starts the tray icon.
    * tick() runs every 200 ms (scheduled with Tk's `after`). Each tick it
      subtracts the elapsed real time from `remaining` while the timer is
      running; when `remaining` reaches 0 it calls switch(alert=True).
    * refresh() redraws the labels, colors, window title and tray icon from the
      current state. It is called every tick and after any user action.
    * Everything the user can do (buttons, right-click menu, tray menu) ends up
      calling the same few methods: toggle_run, reset, skip, open_settings.

    Threading note
    --------------
    Tkinter is NOT thread-safe: only the main thread may touch widgets. The
    tray icon runs in its own thread, so its menu callbacks never call Tk
    methods directly. Instead they drop the method into `self.cmd_q`, and
    tick() (running on the Tk thread) picks them up and runs them safely.

    Display "levels"
    ----------------
    _level 0 = full   (mode, big time, status text, buttons)
    _level 1 = compact (mode + time)
    _level 2 = inline (a single "SIT 12:34" line)
    The level is chosen automatically from the window size (see desired_level).
    """

    def __init__(self):
        """Load settings, set up timer state, build the window, start the tray."""
        self.cfg = load_config()

        # ---- statistics ----
        # The Store holds the data (in memory, or in stats.db if the user allowed
        # writing data); the Recorder turns the timer's state into stored segments.
        self.store = None
        self.rec = None
        self.stats_win = None                  # the Statistics window, when open
        self.last_wall = time.time()           # real-world clock at the previous tick
        if stats is not None:
            try:
                self.store = stats.Store(STATS_PATH if WRITE_ALLOWED else None)
                self.rec = stats.Recorder(self.store)
            except Exception:
                log_error()
                self.store = self.rec = None   # statistics off; the timer itself still works

        # ---- timer state ----
        self.mode = "sit"                          # which period we're in: "sit" or "stand"
        self.remaining = self.duration("sit")      # seconds left in the current period
        self.running = False                       # is the countdown ticking?
        self.started = False                       # has Start ever been pressed (affects wording)?
        self.last = time.monotonic()               # timestamp of the previous tick
        self.flash_on = False                      # currently showing the red alert color?

        # ---- plumbing ----
        self.cmd_q = queue.Queue()   # tray thread -> Tk thread messages (see class docstring)
        self.tray = None             # the pystray Icon, or None if unavailable
        self._tray_key = None        # last (mode, running) drawn on the tray icon
        self._tray_title = None      # last tooltip text sent to the tray icon
        self._scale_job = None       # pending "rescale fonts" callback id (debounce)
        self._last_len = 0           # length of the text the fonts were last sized for
        self._level = 0              # current display level (0 full / 1 compact / 2 inline)
        self._drag = None            # offset of the mouse within the window while dragging
        self._rs = None              # (mouse x, y, width, height) at the start of a resize
        self._resizing = False       # is the user dragging the resize grip right now?
        self._overlay_shown = False  # are the close button + grip currently visible?

        # ---- the main window ----
        self.root = tk.Tk()
        self.root.title("Sit / Stand")
        self.root.resizable(True, True)
        # Now that we're DPI aware, window sizes are in REAL pixels. Compute how
        # much bigger than "normal" (96 DPI) the screen is, e.g. 1.5 at 150%
        # scaling, so the pixel-based sizes in this file can be scaled to match.
        self.dpi = max(1.0, self.root.winfo_fpixels("1i") / 96)
        self.root.minsize(self.px(MIN_W), self.px(MIN_H))
        # overrideredirect(True) removes the title bar and borders entirely.
        self.root.overrideredirect(bool(self.cfg["borderless"]))
        self.root.attributes("-topmost", bool(self.cfg["topmost"]))
        # Intercept the window's close (X) button so we can hide-to-tray instead.
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        try:
            # Restore the remembered size/position, or use a default on first run.
            self.root.geometry(self.cfg["geometry"] or f"{self.px(280)}x{self.px(190)}")
        except tk.TclError:           # corrupt saved geometry string
            self.root.geometry(f"{self.px(280)}x{self.px(190)}")
        # Errors inside Tk callbacks are logged to error.log instead of vanishing.
        self.root.report_callback_exception = lambda *exc: log_error(exc)
        # If the remembered position is off-screen (e.g. a monitor was unplugged
        # or the display scaling changed), move the window back into view.
        self.ensure_on_screen()

        # One big frame that fills the window; everything else lives inside it.
        self.frame = tk.Frame(self.root)
        self.frame.pack(fill="both", expand=True)

        # The text widgets. Fonts and colors are set later by refresh()/apply_scale().
        self.mode_lbl = tk.Label(self.frame, fg="white")     # "SIT" / "STAND"
        self.time_lbl = tk.Label(self.frame, fg="white")     # the countdown (or "SIT 12:34" inline)
        self.status_lbl = tk.Label(self.frame, fg="white")   # "Paused", "Stand up", ...

        # Row of buttons (only visible at level 0).
        self.btn_row = tk.Frame(self.frame)
        self.start_btn = self.make_btn("Start", self.toggle_run, width=7)
        self.make_btn("Reset", self.reset, width=6)
        self.make_btn("Skip", self.skip, width=6)
        self.make_btn("\u2699", self.open_settings, width=3)   # the gear symbol

        # Hover-only overlays for borderless mode: a close button and a resize
        # grip. They're created here but only shown (via place()) on hover.
        self.close_lbl = tk.Label(self.frame, text="\u2715", font=("Segoe UI", 8, "bold"),
                                  fg="white", cursor="hand2", padx=3)
        self.grip_lbl = tk.Label(self.frame, text="\u25e2", font=("Segoe UI", 9),
                                 fg="white", cursor="size_nw_se")
        self.close_lbl.bind("<Button-1>", lambda e: self.on_close())
        # The grip uses press / motion / release to implement drag-to-resize.
        self.grip_lbl.bind("<ButtonPress-1>", self.grip_press)
        self.grip_lbl.bind("<B1-Motion>", self.grip_move)
        self.grip_lbl.bind("<ButtonRelease-1>", self.grip_release)

        # Mouse bindings shared by every part of the timer face:
        #   left-drag = move the window (borderless only)
        #   double-click = toggle compact mode
        #   right-click = context menu
        for w in (self.frame, self.mode_lbl, self.time_lbl, self.status_lbl, self.btn_row):
            w.bind("<ButtonPress-1>", self.drag_start)
            w.bind("<B1-Motion>", self.drag_move)
            w.bind("<ButtonRelease-1>", self.drag_end)
            w.bind("<Double-Button-1>", lambda e: self.toggle_compact())
            w.bind("<Button-3>", self.popup_menu)

        # <Configure> fires whenever the frame changes size, so fonts can rescale.
        self.frame.bind("<Configure>", self.on_resize)
        self.layout()
        self.refresh()
        self.start_tray()
        # Kick off the two repeating loops: the timer tick and the hover check.
        self.root.after(200, self.tick)
        self.root.after(120, self.poll_hover)
        # Once the window has been drawn: register it with the taskbar / Alt+Tab
        # (borderless mode) and make sure it is visible and on top.
        self.root.after(150, self.make_taskbar_window)
        self.bind_keys()
        # Every 2 seconds, check the window hasn't been stranded off-screen.
        self.root.after(2000, self.watch_screen)
        # Write the "start recording" marker (if recording is enabled).
        self.stats_begin()

    # ---- UI building ------------------------------------------------------ #
    def px(self, n):
        """Scale a pixel size designed for a 96-DPI screen to this screen's real pixels."""
        return int(n * self.dpi)

    def make_btn(self, text, cmd, width):
        """Create one white, flat button in the button row and return it.

        text  -- the button label
        cmd   -- function to call when clicked
        width -- button width in characters
        """
        b = tk.Button(self.btn_row, text=text, command=cmd, width=width,
                      relief="flat", bg="#ffffff", fg="#111111",
                      activebackground="#e5e7eb", font=("Segoe UI", 9, "bold"), cursor="hand2")
        b.pack(side="left", padx=3)
        return b

    def layout(self):
        """(Re)pack the widgets for the current display level.

        Tk's pack geometry manager gives space in the order widgets are packed,
        so the bottom items are packed first; the time label (expand=True) then
        takes whatever space is left in the middle.
        """
        # Start from a clean slate: hide everything, then re-add what's needed.
        for w in (self.mode_lbl, self.time_lbl, self.status_lbl, self.btn_row):
            w.pack_forget()
        if self._level == 0:                       # full: mode / time / status / buttons
            self.btn_row.pack(side="bottom", pady=(0, 8))
            self.status_lbl.pack(side="bottom")
            self.mode_lbl.pack(side="top", fill="x")
            self.time_lbl.pack(side="top", fill="both", expand=True)
        elif self._level == 1:                     # compact: just mode + time
            self.mode_lbl.pack(side="top", fill="x")
            self.time_lbl.pack(side="top", fill="both", expand=True)
        else:                                      # inline: only the time label ("SIT 12:34")
            self.time_lbl.pack(side="top", fill="both", expand=True)
        # Re-packing can bury the overlays under other widgets, so bring them back on top.
        if self._overlay_shown:
            self.close_lbl.lift()
            self.grip_lbl.lift()

    def toggle_compact(self):
        """Flip the "force compact layout" setting, save it, and re-fit the display."""
        self.cfg["compact"] = not self.cfg["compact"]
        save_config(self.cfg)
        self.apply_scale()

    # ---- Borderless / move / resize -------------------------------------- #
    def apply_borderless(self):
        """Switch the title bar on or off to match cfg["borderless"] at runtime.

        On Windows the window has to be hidden (withdrawn) while its frame style
        changes, so we withdraw, change, then show it again. We remember the
        geometry first because toggling the frame can nudge the window.
        """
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
            self.set_overlays(False)    # a normal title bar has its own close/resize
        elif was_visible:
            # Toggling the frame resets the window's taskbar registration, so redo it.
            self.root.after(50, self.make_taskbar_window)

    def drag_start(self, e):
        """Mouse pressed on the timer face: remember where inside the window we grabbed it.

        Also takes keyboard focus, so the keyboard shortcuts work right after a click.
        """
        self.root.focus_force()
        if self.cfg["borderless"]:
            # Offset between the mouse (screen coords) and the window's top-left corner.
            self._drag = (e.x_root - self.root.winfo_x(), e.y_root - self.root.winfo_y())

    def drag_move(self, e):
        """Mouse moved with the button held: move the window so the grab point follows the mouse."""
        if self.cfg["borderless"] and self._drag:
            self.root.geometry(f"+{e.x_root - self._drag[0]}+{e.y_root - self._drag[1]}")

    def drag_end(self, _e):
        """Mouse released: stop dragging and remember the new position."""
        if self._drag:
            self._drag = None
            self.remember_geometry()

    def grip_press(self, e):
        """Resize grip pressed: record the mouse position and the current window size."""
        self._resizing = True
        self._rs = (e.x_root, e.y_root, self.root.winfo_width(), self.root.winfo_height())

    def grip_move(self, e):
        """Resize grip dragged: new size = old size + how far the mouse has moved."""
        if not self._rs:
            return
        x0, y0, w0, h0 = self._rs
        w = max(self.px(MIN_W), w0 + e.x_root - x0)      # never smaller than the minimum
        h = max(self.px(MIN_H), h0 + e.y_root - y0)
        self.root.geometry(f"{w}x{h}")           # size only, so the position is untouched

    def grip_release(self, _e):
        """Resize finished: clear the drag state and remember the new size."""
        self._resizing = False
        self._rs = None
        self.remember_geometry()

    def set_overlays(self, show):
        """Show or hide the close button and resize grip (no-op if already in that state).

        place() positions a widget at exact coordinates on top of the others:
        relx/rely are fractions of the parent's size (1.0 = right/bottom edge)
        and anchor says which corner of the overlay sits at that point.
        """
        if show == self._overlay_shown:
            return
        self._overlay_shown = show
        if show:
            self.close_lbl.place(relx=1.0, x=-2, y=2, anchor="ne")        # top-right
            self.grip_lbl.place(relx=1.0, rely=1.0, anchor="se")          # bottom-right
            self.close_lbl.lift()
            self.grip_lbl.lift()
        else:
            self.close_lbl.place_forget()
            self.grip_lbl.place_forget()

    def poll_hover(self):
        """Every 120 ms, show the overlays only while the mouse is over the window.

        We poll the global pointer position instead of using <Enter>/<Leave>
        events because those fire repeatedly as the mouse crosses child widgets,
        which makes the overlays flicker. The grip stays visible mid-resize
        even if the pointer momentarily lags outside the window.
        """
        show = False
        if self.cfg["borderless"] and self.root.state() != "withdrawn":
            px, py = self.root.winfo_pointerxy()                      # mouse position on screen
            rx, ry = self.root.winfo_rootx(), self.root.winfo_rooty() # window's top-left on screen
            w, h = self.root.winfo_width(), self.root.winfo_height()
            show = (rx <= px < rx + w and ry <= py < ry + h) or self._resizing
        self.set_overlays(show)
        self.root.after(120, self.poll_hover)    # schedule the next check

    # ---- Right-click menu -------------------------------------------------- #
    def popup_menu(self, e):
        """Build and show the right-click context menu at the mouse position.

        The menu is rebuilt on every right-click so its labels reflect the
        current state (e.g. "Pause" vs "Resume", "Reset sit timer" vs "Reset
        stand timer", and which checkboxes are ticked).
        """
        m = tk.Menu(self.root, tearoff=0)
        run_label = "Pause" if self.running else ("Resume" if self.started else "Start")
        # (accelerator= only displays the shortcut next to the label; the real key
        # bindings are set up in bind_keys.)
        m.add_command(label=run_label, command=self.toggle_run, accelerator="Space")
        m.add_command(label=f"Reset {self.mode} timer", command=self.reset, accelerator="R")
        m.add_command(label="Skip to other mode", command=self.skip, accelerator="S")
        m.add_separator()

        # Checkbutton menu items need Tk variables to hold their ticked state.
        compact_v = tk.BooleanVar(value=self.cfg["compact"])
        border_v = tk.BooleanVar(value=self.cfg["borderless"])
        top_v = tk.BooleanVar(value=self.cfg["topmost"])
        m._keep = (compact_v, border_v, top_v)   # keep references so Python doesn't garbage-collect them

        def set_compact():
            """Apply the 'Compact mode' checkbox."""
            self.cfg["compact"] = compact_v.get()
            save_config(self.cfg)
            self.apply_scale()

        def set_border():
            """Apply the 'Hide title bar' checkbox."""
            self.cfg["borderless"] = border_v.get()
            save_config(self.cfg)
            self.apply_borderless()

        def set_top():
            """Apply the 'Always on top' checkbox."""
            self.cfg["topmost"] = top_v.get()
            save_config(self.cfg)
            self.root.attributes("-topmost", self.cfg["topmost"])

        m.add_checkbutton(label="Compact mode", variable=compact_v, command=set_compact)
        m.add_checkbutton(label="Hide title bar", variable=border_v, command=set_border)
        m.add_checkbutton(label="Always on top", variable=top_v, command=set_top)
        m.add_separator()
        m.add_command(label="Statistics...", command=self.open_stats, accelerator="T")
        m.add_command(label="Settings...", command=self.open_settings)
        m.add_command(label="Reset window position", command=self.reset_window_position,
                      accelerator="Home")
        if self.tray:
            m.add_command(label="Hide to tray", command=self.toggle_window)
        m.add_command(label="Quit", command=self.quit_app, accelerator="Ctrl+Q")
        try:
            # Giving the window focus first helps the menu dismiss properly when
            # the user clicks elsewhere (borderless windows are quirky here).
            self.root.focus_force()
            m.tk_popup(e.x_root, e.y_root)
        finally:
            m.grab_release()     # always release Tk's mouse grab, even if popup fails

    # ---- Scaling ---------------------------------------------------------- #
    def on_resize(self, _event=None):
        """The frame changed size: schedule a font rescale.

        Resizing fires a flood of events, so we "debounce": cancel any pending
        rescale and schedule a fresh one 30 ms out. Only the last event in a
        burst actually does the work.
        """
        if self._scale_job:
            self.root.after_cancel(self._scale_job)
        self._scale_job = self.root.after(30, self.apply_scale)

    def desired_level(self, w, h):
        """Pick the display level (0/1/2) for a window of w x h pixels.

        Level 0 needs enough room for the buttons and isn't used when compact
        is forced. Otherwise a short window gets the single-line level 2, and
        anything else gets level 1.
        """
        if not self.cfg["compact"] and w >= self.px(FULL_W) and h >= self.px(FULL_H):
            return 0
        return 2 if h < self.px(INLINE_H) else 1

    def apply_scale(self):
        """Choose the layout level and size the fonts to fill the window.

        Font sizes are given as NEGATIVE numbers, which Tk interprets as pixels
        instead of points. That lets us compute sizes directly from the window's
        pixel dimensions. The size is the smaller of what the height allows and
        what the width allows, so text always fits both ways.
        """
        self._scale_job = None                   # this pending job is now running
        w, h = self.frame.winfo_width(), self.frame.winfo_height()
        if w < 20 or h < 10:                      # window not drawn/laid out yet
            return
        lvl = self.desired_level(w, h)
        if lvl != self._level:                    # crossed a size threshold: swap layouts
            self._level = lvl
            self.layout()
            self.refresh()

        chars = max(5, len(self.time_lbl.cget("text")))   # how many characters must fit across
        if self._level == 2:
            t = (h - 6) / 1.3                     # one line of text
        elif self._level == 1:
            t = (h - 6) / 2.0                     # mode label + time label stacked
        else:
            t = (h - self.px(52) - 6) / 2.0                # also reserve room for status line + buttons
        t = min(t, (w - 10) / (chars * 0.60))     # Consolas chars are ~0.6x as wide as tall
        t = max(8, int(t))
        self.time_lbl.configure(font=("Consolas", -t, "bold"))
        self.mode_lbl.configure(font=("Segoe UI", -max(8, int(t * 0.5)), "bold"))
        self.status_lbl.configure(font=("Segoe UI", -max(10, min(16, int(t * 0.22)))))
        self._last_len = chars

    # ---- State ------------------------------------------------------------ #
    def duration(self, mode):
        """Length of the given mode's period in seconds (never less than 1 second)."""
        return max(1.0, float(self.cfg[f"{mode}_min"]) * 60)

    def color(self):
        """Current background color: red while flashing, otherwise the mode's color."""
        return FLASH if self.flash_on else COLORS[self.mode]

    def refresh(self):
        """Redraw everything that depends on state: colors, text, buttons, title, tray.

        Safe and cheap to call as often as we like; it only reads state and
        updates widgets.
        """
        c = self.color()
        for w in (self.frame, self.mode_lbl, self.time_lbl, self.status_lbl,
                  self.btn_row, self.close_lbl, self.grip_lbl):
            w.configure(bg=c)
        time_text = fmt(self.remaining)
        word = "SIT" if self.mode == "sit" else "STAND"
        # At the single-line level the mode word is merged into the time label.
        shown = f"{word} {time_text}" if self._level == 2 else time_text
        self.mode_lbl.configure(text=word)
        self.time_lbl.configure(text=shown)
        # If the text got longer/shorter (e.g. 59:59 -> 1:00:00 style changes),
        # the fonts need re-fitting.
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
        self.root.title(f"{label} {time_text}")      # also shows in the taskbar / Alt-Tab
        self.update_tray(label, time_text)

    def tick(self):
        """The heartbeat: runs every 200 ms for the life of the program.

        1. Run any commands queued by the tray thread.
        2. If running, subtract the real time since the last tick.
        3. If time is up, switch modes (with an alert).
        4. Redraw and schedule the next tick.

        We measure real elapsed time with time.monotonic() instead of assuming
        "200 ms passed". That keeps the countdown accurate even if a tick runs
        late, and monotonic() never jumps when the system clock changes.
        """
        self.drain_commands()
        if show_requested():               # another copy was launched: come to the front
            self.show_window()
        now = time.monotonic()
        wall = time.time()
        # Sleep detection: ticks are ~0.2 s apart, so a big jump of the real-world
        # clock means the computer was asleep (or frozen). That stretch is recorded
        # as gray, and the countdown doesn't advance through it (so we ignore the
        # elapsed time this once, whether or not monotonic() counted the sleep).
        slept = wall - self.last_wall > SLEEP_GAP_SECS
        if slept and self.rec and self.cfg["record_stats"]:
            self.rec.record_gap(self.last_wall, wall)
        if self.running and not slept:
            self.remaining -= now - self.last
            if self.remaining <= 0:
                self.switch(alert=True)
        self.last = now
        self.last_wall = wall
        self.stats_sync(wall)
        self.refresh()
        self.root.after(200, self.tick)

    def toggle_run(self):
        """Start, pause or resume the countdown.

        Resetting `last` to "now" matters: without it, the time spent paused
        would be subtracted on the next tick.
        """
        self.running = not self.running
        self.started = True
        self.last = time.monotonic()
        self.stats_sync()
        self.refresh()

    def reset(self):
        """Reset the CURRENT timer to its full length.

        Sit stays sit and stand stays stand. The running/paused state is left
        exactly as it was, so a running timer restarts and a paused timer stays
        paused at the full time.
        """
        self.remaining = self.duration(self.mode)
        self.last = time.monotonic()
        self.flash_on = False
        self.refresh()

    def skip(self):
        """Jump straight to the other mode, without playing a sound or notification."""
        self.switch(alert=False)

    def switch(self, alert):
        """Flip between sit and stand and load the new period's full time.

        alert -- True when the switch was caused by the timer running out (play
                 the sound, show the toast, flash); False for a manual skip.

        If the "auto_start" setting is off, a switch caused by the timer
        running out leaves the new period paused at its full length, waiting
        for the user to press Start. A manual skip never changes whether the
        timer is running, since the user is already interacting with it.
        """
        self.mode = "stand" if self.mode == "sit" else "sit"
        self.remaining = self.duration(self.mode)
        self.last = time.monotonic()
        if alert and not self.cfg["auto_start"]:
            self.running = False     # stop counting down until the user restarts it
            self.started = False     # status line goes back to "Press Start"
        self.stats_sync()            # the recorded state (sit / stand / gray) may have changed
        if alert:
            self.alert()

    # ---- Alerts ----------------------------------------------------------- #
    def alert(self):
        """Tell the user it's time to switch: sound, toast, and a red flash.

        Called right after the mode has flipped, so self.mode is the mode the
        user should now be in.
        """
        m = self.mode
        play_sound(self.cfg[f"{m}_sound"], self.cfg[f"{m}_wav"], self.cfg["repeats"])
        if self.cfg["notify"]:
            if m == "stand":
                show_toast("Time to STAND", f"Stand for {self.cfg['stand_min']:g} minutes.")
            else:
                show_toast("Time to SIT", f"Sit for {self.cfg['sit_min']:g} minutes.")
        # If the window is tucked away in the tray, leave it there (sound + toast do the job).
        if self.root.state() != "withdrawn":
            self.root.deiconify()    # un-minimize if needed
            self.root.lift()         # bring above other windows
        self.flash(8)

    def flash(self, n):
        """Blink the background red/normal; n is how many toggles remain.

        Each call flips the color and schedules itself again 350 ms later until
        n reaches 0. (8 toggles = 4 red flashes over about 2.8 seconds.)
        """
        if n <= 0:
            self.flash_on = False
            return
        self.flash_on = not self.flash_on
        self.root.after(350, lambda: self.flash(n - 1))

    # ---- Tray ------------------------------------------------------------- #
    def start_tray(self):
        """Create the system tray icon and its right-click menu (if pystray is available).

        run_detached() starts the tray's own message loop in a background thread
        so it runs alongside Tk's mainloop. Because that thread must not touch
        Tk widgets directly, every menu action is wrapped by `post` so that it
        merely puts the real method on cmd_q; tick() runs it on the Tk thread.
        """
        if not TRAY_OK:
            return
        q = self.cmd_q

        def post(fn):
            """Wrap `fn` so that calling the result queues `fn` instead of running it.

            pystray calls menu callbacks with (icon, item) arguments, so the
            wrapper accepts those (and ignores them).
            """
            return lambda icon=None, item=None: q.put(fn)

        menu = pystray.Menu(
            # default=True makes this the action for a left-click on the icon.
            pystray.MenuItem("Show / Hide window", post(self.toggle_window), default=True),
            # A callable as the text is re-evaluated each time the menu opens,
            # so the label always matches the current state.
            pystray.MenuItem(lambda item: "Pause" if self.running else ("Resume" if self.started else "Start"),
                             post(self.toggle_run)),
            pystray.MenuItem(lambda item: f"Reset {self.mode} timer", post(self.reset)),
            pystray.MenuItem("Skip to other mode", post(self.skip)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Statistics...", post(self.open_stats)),
            pystray.MenuItem("Settings...", post(self.show_settings_from_tray)),
            pystray.MenuItem("Reset window position", post(self.reset_window_position)),
            pystray.MenuItem("Quit", post(self.quit_app)),
        )
        try:
            self.tray = pystray.Icon(APP_NAME, make_tray_image(self.mode, False), "Sit / Stand Timer", menu)
            self.tray.run_detached()
        except Exception:
            self.tray = None     # tray failed to start; carry on without it

    def update_tray(self, label, time_text):
        """Refresh the tray icon image and tooltip from the current state.

        To avoid needless work (this is called ~5 times a second) the icon is
        only redrawn when the (mode, running) pair changes, and the tooltip is
        only updated when its text changes.
        """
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
        except Exception:        # the tray can misbehave during shutdown; never crash over it
            pass

    def drain_commands(self):
        """Run every callable waiting in cmd_q (put there by the tray thread).

        Called from tick(), i.e. on the Tk thread, where touching widgets is safe.
        """
        try:
            while True:
                self.cmd_q.get_nowait()()   # take one callable off the queue and call it
        except queue.Empty:                 # raised when the queue has nothing left
            pass

    def remember_geometry(self):
        """Store the window's current size/position in the config and save it.

        Only done when the window is in its normal state: while hidden or
        minimized, geometry() would report misleading values.
        """
        if self.root.state() == "normal":
            self.cfg["geometry"] = self.root.geometry()
            save_config(self.cfg)

    def toggle_window(self):
        """Hide the window to the tray if it's showing, or show it if it's hidden."""
        if self.root.state() in ("withdrawn", "iconic"):
            self.show_window()
        else:
            self.remember_geometry()
            self.root.withdraw()

    def show_window(self):
        """Bring the window back from the tray/minimized state and focus it."""
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def point_on_screen(self, x, y):
        """Return True if the screen point (x, y) lies on a monitor that is connected right now.

        On Windows this asks the OS directly (MonitorFromPoint with flag 0 =
        MONITOR_DEFAULTTONULL, which returns nothing if the point isn't on any
        monitor). That is accurate for multi-monitor setups, including layouts
        where a monitor sits to the left of or above the main one. If that
        isn't available, we fall back to a simple check against the main screen.
        """
        if os.name == "nt":
            try:
                import ctypes
                from ctypes import wintypes
                user32 = ctypes.windll.user32
                user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
                user32.MonitorFromPoint.restype = ctypes.c_void_p
                return bool(user32.MonitorFromPoint(wintypes.POINT(int(x), int(y)), 0))
            except Exception:
                pass
        return 0 <= x < self.root.winfo_screenwidth() and 0 <= y < self.root.winfo_screenheight()

    def ensure_on_screen(self):
        """If the window's centre is not on any connected monitor, move it back into view.

        Parses the window's "WIDTHxHEIGHT+X+Y" geometry string (negative
        positions appear as "+-1500" or "-1500", which the pattern handles) and
        tests the window's centre point. If that point isn't on a monitor, the
        window is stranded (for example its monitor was unplugged), so it is
        reset to the top-right corner of the main screen.
        """
        try:
            self.root.update_idletasks()
            m = re.match(r"(\d+)x(\d+)([+-]-?\d+)([+-]-?\d+)", self.root.geometry())
            if not m:
                return                          # no explicit position yet; nothing to check
            w, h = int(m.group(1)), int(m.group(2))
            x, y = (int(g.replace("+", "")) for g in m.group(3, 4))
            if not self.point_on_screen(x + w // 2, y + h // 2):
                self.reset_window_position()
        except Exception:
            log_error()

    def watch_screen(self):
        """Every 2 seconds: if the window is showing, make sure it hasn't been stranded.

        This handles monitors being unplugged or a laptop being undocked while
        the timer is running. Windows does not move borderless windows for you
        in that situation, so we do it ourselves.
        """
        if self.root.state() == "normal":
            self.ensure_on_screen()
        self.root.after(2000, self.watch_screen)

    def make_taskbar_window(self):
        """Make the window show up in the taskbar and Alt+Tab, even when borderless.

        Why this is needed: a window whose title bar was removed with Tk's
        overrideredirect() is treated by Windows as a tool/pop-up window, so it
        gets no taskbar button and is skipped by Alt+Tab. If it ends up behind
        other windows or off-screen there is then no way to select it.

        The fix is to change the window's "extended style" flags directly:
        turn OFF WS_EX_TOOLWINDOW and turn ON WS_EX_APPWINDOW, which means
        "treat me as a normal application window". Windows only re-reads those
        flags when a window is shown again, so we hide it and show it a moment
        later. Tk's winfo_id() is the inner client area; the real top-level
        window (the one with the style flags) is its parent.

        Finally we always make sure the window is shown and focused.
        """
        try:
            if os.name == "nt" and self.cfg["borderless"]:
                import ctypes
                GWL_EXSTYLE = -20
                WS_EX_APPWINDOW = 0x00040000
                WS_EX_TOOLWINDOW = 0x00000080
                user32 = ctypes.windll.user32
                # Declare argument/return types so 64-bit window handles aren't truncated.
                user32.GetParent.argtypes = [ctypes.c_void_p]
                user32.GetParent.restype = ctypes.c_void_p
                user32.GetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int]
                user32.GetWindowLongW.restype = ctypes.c_long
                user32.SetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_long]
                user32.SetWindowLongW.restype = ctypes.c_long
                self.root.update_idletasks()
                hwnd = user32.GetParent(self.root.winfo_id())
                style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
                style = (style & ~WS_EX_TOOLWINDOW) | WS_EX_APPWINDOW
                user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)
                if self.root.state() != "withdrawn":
                    # Hide now, show again shortly, so Windows applies the new style.
                    self.root.withdraw()
                    self.root.after(30, self.show_window)
                    return
        except Exception:
            log_error()
        if self.root.state() != "withdrawn":
            self.show_window()

    def bind_keys(self):
        """Register keyboard shortcuts (they work whenever the timer window has focus).

        This is what makes the timer controllable even when its title bar and
        buttons are hidden or tiny: Alt+Tab to the window, then press a key.
        Both lower- and upper-case letters are bound so Caps Lock doesn't matter.
        """
        r = self.root
        r.bind("<space>", lambda e: self.toggle_run())
        for key in ("r", "R"):
            r.bind(f"<{key}>", lambda e: self.reset())
        for key in ("s", "S"):
            r.bind(f"<{key}>", lambda e: self.skip())
        r.bind("<Home>", lambda e: self.reset_window_position())
        for key in ("t", "T"):
            r.bind(f"<{key}>", lambda e: self.open_stats())
        for key in ("q", "Q"):
            r.bind(f"<Control-{key}>", lambda e: self.quit_app())

    def reset_window_position(self):
        """Put the window back at its default size in the top-right of the main screen.

        Also available from the right-click and tray menus, as a rescue if the
        window ever ends up somewhere you can't see or reach.
        """
        w, h = self.px(280), self.px(190)
        x = max(0, self.root.winfo_screenwidth() - w - self.px(20))
        self.root.geometry(f"{w}x{h}+{x}+{self.px(20)}")
        self.show_window()
        self.remember_geometry()

    def show_settings_from_tray(self):
        """Tray's "Settings..." item: make sure the window is visible, then open settings."""
        self.show_window()
        self.open_settings()

    # ---- Settings --------------------------------------------------------- #
    def open_settings(self):
        """Open the settings dialog.

        All the controls are bound to temporary Tk variables (sit_var, etc.).
        Nothing touches self.cfg until the user presses Save (see apply()), so
        Cancel really does cancel.
        """
        win = tk.Toplevel(self.root)             # a separate dialog window
        win.title("Settings")
        win.resizable(False, False)
        win.transient(self.root)                 # tie it to the main window
        win.attributes("-topmost", True)         # keep it above the always-on-top timer
        pad = {"padx": 8, "pady": 5}             # shared grid padding

        # --- durations ---
        sit_var = tk.StringVar(value=f"{self.cfg['sit_min']:g}")      # :g drops a trailing ".0"
        stand_var = tk.StringVar(value=f"{self.cfg['stand_min']:g}")
        ttk.Label(win, text="Sit duration (min)").grid(row=0, column=0, sticky="w", **pad)
        ttk.Spinbox(win, from_=0.1, to=480, increment=5, width=8, textvariable=sit_var).grid(row=0, column=1, **pad)
        ttk.Label(win, text="Stand duration (min)").grid(row=1, column=0, sticky="w", **pad)
        ttk.Spinbox(win, from_=0.1, to=480, increment=5, width=8, textvariable=stand_var).grid(row=1, column=1, **pad)

        ttk.Separator(win).grid(row=2, column=0, columnspan=4, sticky="ew", pady=4)

        # --- sounds: one block of controls for sit, one for stand ---
        vars_ = {}    # {"sit": (sound_var, wav_var), "stand": (sound_var, wav_var)}
        for i, (label, key) in enumerate((("Sound when time to SIT", "sit"),
                                          ("Sound when time to STAND", "stand"))):
            row = 3 + i * 2                       # each block uses two grid rows
            sv = tk.StringVar(value=self.cfg[f"{key}_sound"])    # selected sound name
            wv = tk.StringVar(value=self.cfg[f"{key}_wav"])      # custom .wav path
            vars_[key] = (sv, wv)
            ttk.Label(win, text=label).grid(row=row, column=0, sticky="w", **pad)
            ttk.Combobox(win, textvariable=sv, values=ALL_SOUNDS, state="readonly",
                         width=22).grid(row=row, column=1, columnspan=2, **pad)
            # Default arguments (s=sv, w=wv) freeze this loop iteration's variables.
            # Without them, every button would use the LAST iteration's values.
            ttk.Button(win, text="Test", width=6,
                       command=lambda s=sv, w=wv: play_sound(s.get(), w.get(), 1)).grid(row=row, column=3, **pad)

            def browse(s=sv, w=wv):
                """Let the user pick a .wav file; selecting one switches the sound to CUSTOM."""
                p = filedialog.askopenfilename(parent=win, title="Choose a .wav file",
                                               filetypes=[("WAV audio", "*.wav")])
                if p:
                    w.set(p)
                    s.set(CUSTOM)

            ttk.Label(win, textvariable=wv, foreground="#666", width=30).grid(
                row=row + 1, column=0, columnspan=3, sticky="w", padx=8)
            ttk.Button(win, text="Browse .wav", command=browse).grid(row=row + 1, column=3, **pad)

        ttk.Separator(win).grid(row=7, column=0, columnspan=4, sticky="ew", pady=4)

        # --- repeat count and checkboxes ---
        rep_var = tk.StringVar(value=str(self.cfg["repeats"]))
        ttk.Label(win, text="Repeat sound").grid(row=8, column=0, sticky="w", **pad)
        ttk.Spinbox(win, from_=1, to=10, width=8, textvariable=rep_var).grid(row=8, column=1, **pad)

        notify_var = tk.BooleanVar(value=self.cfg["notify"])
        top_var = tk.BooleanVar(value=self.cfg["topmost"])
        tray_var = tk.BooleanVar(value=self.cfg["close_to_tray"])
        border_var = tk.BooleanVar(value=self.cfg["borderless"])
        auto_var = tk.BooleanVar(value=self.cfg["auto_start"])
        write_var = tk.BooleanVar(value=self.cfg["allow_write"])
        record_var = tk.BooleanVar(value=self.cfg["record_stats"])
        clock_var = tk.BooleanVar(value=self.cfg["clock_24h"])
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
            tray_cb.state(["disabled"])          # meaningless without a tray icon
        ttk.Checkbutton(win, text="Hide title bar (drag to move, corner grip to resize)",
                        variable=border_var).grid(row=12, column=0, columnspan=4, sticky="w", **pad)
        ttk.Checkbutton(win, text="Auto-start the next timer after a switch",
                        variable=auto_var).grid(row=13, column=0, columnspan=4, sticky="w", **pad)

        ttk.Separator(win).grid(row=14, column=0, columnspan=4, sticky="ew", pady=4)
        # The data-writing permission. Off by default; nothing is saved to disk until this is ticked.
        ttk.Checkbutton(win, text="Allow app to write data to APPDATA (saves your settings; "
                                  "statistics in a future update)",
                        variable=write_var).grid(row=15, column=0, columnspan=4, sticky="w", **pad)
        ttk.Label(win, foreground="#666", wraplength=420, justify="left",
                  text=("While off, nothing is written to your computer and settings reset every "
                        "time the app starts. While on, a config file recording this permission "
                        f"and your settings is kept in:\n{CONFIG_DIR}")
                  ).grid(row=16, column=0, columnspan=4, sticky="w", padx=8)
        rec_cb = ttk.Checkbutton(win, text="Record statistics (sit/stand history)", variable=record_var)
        rec_cb.grid(row=17, column=0, columnspan=4, sticky="w", **pad)
        ttk.Checkbutton(win, text="Use 24-hour clock in statistics",
                        variable=clock_var).grid(row=18, column=0, columnspan=4, sticky="w", **pad)
        if stats is None:
            rec_cb.state(["disabled"])           # sit_stand_stats.py wasn't found next to this file
        if not TRAY_OK:
            ttk.Label(win, foreground="#666", wraplength=420, justify="left",
                      text="Tray icon unavailable. To enable it: pip install pystray pillow"
                      ).grid(row=19, column=0, columnspan=4, sticky="w", padx=8, pady=(6, 0))

        def to_float(v, default):
            """Parse a spinbox's text as a number (minimum 0.1); keep `default` if it isn't one."""
            try:
                return max(0.1, float(v.get()))
            except ValueError:
                return default

        def apply():
            """Save button: copy every control's value into self.cfg and apply it."""
            old_sit, old_stand = self.cfg["sit_min"], self.cfg["stand_min"]
            self.cfg["sit_min"] = to_float(sit_var, old_sit)
            self.cfg["stand_min"] = to_float(stand_var, old_stand)
            for key, (sv, wv) in vars_.items():
                self.cfg[f"{key}_sound"] = sv.get()
                self.cfg[f"{key}_wav"] = wv.get()
            try:
                self.cfg["repeats"] = max(1, min(10, int(float(rep_var.get()))))
            except ValueError:
                pass                              # bad input: keep the old value
            self.cfg["notify"] = bool(notify_var.get())
            self.cfg["topmost"] = bool(top_var.get())
            self.cfg["close_to_tray"] = bool(tray_var.get())
            self.cfg["auto_start"] = bool(auto_var.get())
            self.cfg["clock_24h"] = bool(clock_var.get())
            record_changed = bool(record_var.get()) != bool(self.cfg["record_stats"])
            self.cfg["record_stats"] = bool(record_var.get())
            border_changed = bool(border_var.get()) != bool(self.cfg["borderless"])
            self.cfg["borderless"] = bool(border_var.get())
            self.root.attributes("-topmost", self.cfg["topmost"])

            # If the user changed the duration of the period we're currently in,
            # shift the live countdown by the same amount (so lengthening a
            # 45-minute sit to 60 adds 15 minutes to what's left).
            old = old_sit if self.mode == "sit" else old_stand
            new = self.cfg[f"{self.mode}_min"]
            self.remaining = max(1.0, self.remaining + (new - old) * 60)

            # --- the data-writing permission ---
            want_write = bool(write_var.get())
            if want_write and not self.cfg["allow_write"]:
                # Permission granted: from here on saves work, and the save_config
                # call just below creates the config file recording the permission.
                self.cfg["allow_write"] = True
                set_write_allowed(True)
                self.stats_move_to_disk()        # keep this session's statistics too
            elif not want_write and self.cfg["allow_write"]:
                # Permission withdrawn: warn (offering to export statistics first),
                # then delete everything that was saved.
                has_stats = bool(self.store and self.store.has_data())
                msg = ("Turning this off will delete everything this app has saved in:\n"
                       f"{CONFIG_DIR}\n\n"
                       "  \u2022 your settings file\n"
                       "  \u2022 the error log\n"
                       + ("  \u2022 your saved statistics\n" if has_stats else "") +
                       "\nYour current settings" + (" and this session's statistics" if has_stats else "") +
                       " stay in memory until you close the app, but won't be remembered next time.")
                if self.ask_delete(win, "Stop saving data?", msg, can_export=has_stats) == "delete":
                    self.stats_move_to_memory()  # release the database file so it can be deleted
                    delete_saved_data()
                    self.cfg["allow_write"] = False
                    set_write_allowed(False)
                # If the user cancels, permission simply stays on.

            # --- turning statistics recording on or off ---
            if record_changed and self.rec:
                if self.cfg["record_stats"]:
                    self.stats_begin()
                else:
                    self.rec.stop_session(time.time())
            save_config(self.cfg)               # does nothing unless permission is on
            win.destroy()
            if border_changed:                   # do this after closing the dialog
                self.apply_borderless()

        btns = ttk.Frame(win)
        btns.grid(row=20, column=0, columnspan=4, pady=10)
        ttk.Button(btns, text="Save", command=apply).pack(side="left", padx=6)
        ttk.Button(btns, text="Cancel", command=win.destroy).pack(side="left", padx=6)

    # ---- Statistics: recording -------------------------------------------- #
    def stats_begin(self):
        """Start recording (writes the "start recording" marker) if recording is enabled."""
        if not self.rec or not self.cfg["record_stats"]:
            return
        self.rec.start_session(time.time())
        self.stats_sync()

    def stats_sync(self, wall=None):
        """Tell the Recorder what the timer is doing right now.

        sit / stand while the timer is running, "gray" otherwise (paused, not
        started, waiting for Start, ...). Cheap: the Recorder only writes when
        the state actually changes, plus a save about once a minute.
        """
        if not self.rec or not self.cfg["record_stats"]:
            return
        wall = time.time() if wall is None else wall
        self.rec.set_state(self.mode if self.running else "gray", wall)
        self.rec.heartbeat(wall)

    def stats_move_to_disk(self):
        """Permission was just granted: move this session's statistics into stats.db."""
        if not self.store:
            return
        try:
            now = time.time()
            if self.rec:
                self.rec.flush(now)                  # make the copy end exactly "now"
            if not self.store.attach_disk(STATS_PATH) and self.rec:
                self.rec.rebind(now)                 # an old file was merged: row ids changed
        except Exception:
            log_error()

    def stats_move_to_memory(self):
        """Permission is being withdrawn: release stats.db so it can be deleted, keep data in memory."""
        if not self.store:
            return
        try:
            if self.rec:
                self.rec.flush(time.time())
            self.store.detach_to_memory()
        except Exception:
            log_error()

    # ---- Statistics: data controls (export / import / delete) ------------- #
    def _delete_dialog(self, parent, title, message, can_export, delete_label):
        """Show the warning dialog and return "export", "delete" or "cancel"."""
        result = {"v": "cancel"}
        dlg = tk.Toplevel(parent)
        dlg.title(title)
        dlg.transient(parent)
        dlg.resizable(False, False)
        dlg.attributes("-topmost", True)
        ttk.Label(dlg, text=message, wraplength=self.px(440), justify="left").pack(padx=18, pady=(18, 12))
        row = ttk.Frame(dlg)
        row.pack(pady=(0, 16))

        def pick(value):
            result["v"] = value
            dlg.destroy()

        if can_export:
            ttk.Button(row, text="Export statistics first...", command=lambda: pick("export")).pack(side="left", padx=6)
        ttk.Button(row, text=delete_label, command=lambda: pick("delete")).pack(side="left", padx=6)
        ttk.Button(row, text="Cancel", command=lambda: pick("cancel")).pack(side="left", padx=6)
        dlg.protocol("WM_DELETE_WINDOW", lambda: pick("cancel"))
        dlg.wait_visibility()
        dlg.grab_set()                       # make the dialog modal
        parent.wait_window(dlg)
        return result["v"]

    def ask_delete(self, parent, title, message, can_export=True, delete_label="Delete everything"):
        """Warn the user before deleting data; returns "delete" or "cancel".

        If the user picks "Export statistics first...", the export runs and the
        warning is shown again, so deleting is always a separate, deliberate click.
        """
        while True:
            choice = self._delete_dialog(parent, title, message, can_export, delete_label)
            if choice == "export":
                self.export_stats(parent)
                continue
            return choice

    def export_stats(self, parent):
        """Save all statistics to a CSV file the user chooses."""
        if not self.store:
            return
        path = filedialog.asksaveasfilename(
            parent=parent, title="Export statistics", defaultextension=".csv",
            initialfile="sit_stand_statistics.csv", filetypes=[("CSV file", "*.csv")])
        if not path:
            return
        try:
            if self.rec:
                self.rec.flush(time.time())
            n = self.store.export_csv(path)
            messagebox.showinfo("Export complete", f"Exported {n} periods to:\n{path}", parent=parent)
        except OSError as e:
            messagebox.showerror("Export failed", str(e), parent=parent)

    def import_stats(self, parent):
        """Merge a statistics CSV file into the current data (never replaces anything)."""
        if not self.store:
            return
        path = filedialog.askopenfilename(
            parent=parent, title="Import statistics", filetypes=[("CSV file", "*.csv"), ("All files", "*.*")])
        if not path:
            return
        try:
            if self.rec:
                self.rec.flush(time.time())
            r = self.store.import_csv(path)
        except (OSError, ValueError) as e:
            messagebox.showerror("Import failed", str(e), parent=parent)
            return
        messagebox.showinfo(
            "Import complete",
            f"Added {r['added']} periods.\n"
            f"Skipped {r['skipped_overlap']} that overlap data you already have.\n"
            f"Ignored {r['invalid']} rows that couldn't be read.", parent=parent)

    def delete_statistics(self, parent):
        """Delete ALL statistics (not settings), after a warning that offers to export first."""
        if not self.store:
            return
        msg = ("This will permanently delete all of your recorded sit/stand statistics, "
               + ("including the saved copy in:\n" + STATS_PATH if self.store.on_disk
                  else "from this session.")
               + "\n\nYour settings are not affected. Recording continues from now.")
        if self.ask_delete(parent, "Delete all statistics?", msg,
                           can_export=self.store.has_data(), delete_label="Delete statistics") == "delete":
            self.store.clear_all()
            if self.rec:
                self.rec.rebind(time.time())      # the old rows are gone: continue on fresh ones

    # ---- Statistics window (charts come next) ------------------------------ #
    def open_stats(self):
        """Open the Statistics window, or bring it forward if it's already open."""
        if not self.store:
            messagebox.showinfo(
                "Statistics unavailable",
                "Statistics need the file sit_stand_stats.py in the same folder as this program.")
            return
        if self.stats_win is not None and self.stats_win.winfo_exists():
            self.stats_win.deiconify()
            self.stats_win.lift()
            self.stats_win.focus_force()
            return
        self.build_stats_window()

    def build_stats_window(self):
        """Create the Statistics window: today's totals plus the Data menu (export/import/delete)."""
        win = tk.Toplevel(self.root)
        self.stats_win = win
        win.title("Statistics")
        win.geometry(f"{self.px(480)}x{self.px(340)}")
        win.attributes("-topmost", bool(self.cfg["topmost"]))
        outer = ttk.Frame(win, padding=16)
        outer.pack(fill="both", expand=True)

        top = ttk.Frame(outer)
        top.pack(fill="x")
        ttk.Label(top, text="Today so far", font=("Segoe UI", 12, "bold")).pack(side="left")
        mb = ttk.Menubutton(top, text="Data \u25be")
        mb.pack(side="right")
        menu = tk.Menu(mb, tearoff=0)
        menu.add_command(label="Export statistics (CSV)...", command=lambda: self.export_stats(win))
        menu.add_command(label="Import statistics (CSV)...", command=lambda: self.import_stats(win))
        menu.add_separator()
        menu.add_command(label="Delete all statistics...", command=lambda: self.delete_statistics(win))
        mb["menu"] = menu

        # One row per state: a color swatch (the same colors the timer uses), a name, and today's total.
        vals = {}
        grid = ttk.Frame(outer)
        grid.pack(fill="x", pady=(12, 8))
        rows = (("sit", "Sitting", COLORS["sit"]), ("stand", "Standing", COLORS["stand"]),
                ("gray", "Paused / not started / asleep", PAUSED_GRAY))
        for i, (key, label, color) in enumerate(rows):
            tk.Label(grid, width=2, bg=color).grid(row=i, column=0, padx=(0, 8), pady=3)
            ttk.Label(grid, text=label).grid(row=i, column=1, sticky="w")
            v = tk.StringVar()
            vals[key] = v
            ttk.Label(grid, textvariable=v, font=("Segoe UI", 11, "bold")).grid(row=i, column=2, sticky="e", padx=(24, 0))
        grid.columnconfigure(1, weight=1)

        status = tk.StringVar()
        ttk.Label(outer, textvariable=status, wraplength=self.px(440), foreground="#555").pack(anchor="w", pady=(4, 8))
        ttk.Label(outer, text="The Timeline and Totals charts are coming in the next update.",
                  foreground="#555").pack(anchor="w")

        def update():
            """Refresh the numbers once a second while the window is open."""
            if not win.winfo_exists():
                return
            now = time.time()
            if self.rec:
                self.rec.flush(now)              # include the still-growing current segment
            midnight = stats.local_midnight(now)
            tomorrow = stats.local_midnight(now, days_ago=-1)
            totals = self.store.totals_between(midnight, tomorrow)
            for key, var in vals.items():
                var.set(stats.fmt_duration(totals[key]))
            if not self.cfg["record_stats"]:
                status.set("Recording is turned off in Settings.")
            elif self.store.on_disk:
                status.set(f"Saved to: {STATS_PATH}")
            else:
                status.set("Kept in memory only (lost when the app closes). Turn on the APPDATA "
                           "option in Settings to keep your history.")
            win.after(1000, update)

        update()

    # ---- Lifecycle -------------------------------------------------------- #
    def on_close(self):
        """The window's close button (X) was pressed.

        With a tray icon and "close to tray" enabled we just hide the window and
        keep timing in the background; otherwise we quit completely.
        """
        if self.tray and self.cfg["close_to_tray"]:
            self.remember_geometry()     # also saves the config to disk
            self.root.withdraw()
        else:
            self.quit_app()

    def quit_app(self):
        """Save settings, stop the tray icon, and close the program."""
        self.remember_geometry()
        save_config(self.cfg)
        if self.rec:
            self.rec.stop_session(time.time())    # the "stop recording" marker
        if self.store:
            self.store.close()
        if self.tray:
            try:
                self.tray.stop()     # ends the tray thread and removes the icon
            except Exception:
                pass
        self.root.destroy()          # ends Tk's mainloop, which ends the program

    def run(self):
        """Hand control to Tk's event loop. Returns only when the window is destroyed."""
        self.root.mainloop()


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #
# This block runs only when the file is executed directly (double-clicked or
# `python sit_stand_timer.pyw`), not when it is imported by another script.
if __name__ == "__main__":
    if not acquire_single_instance():
        sys.exit(0)        # another copy is already running; it has been asked to come forward
    try:
        App().run()
    except Exception:
        # Startup/crash safety net: write the error to error.log and, on
        # Windows, show a message box so the failure isn't silent.
        log_error()                       # only writes a file if the user allowed it
        if os.name == "nt":
            try:
                import ctypes
                # If we may not write a log file, put the error details in the box itself.
                if WRITE_ALLOWED:
                    details = f"Details were saved to:\n{LOG_PATH}"
                else:
                    details = "Details:\n" + traceback.format_exc()[-1200:]
                ctypes.windll.user32.MessageBoxW(
                    0,
                    "The Sit/Stand Timer hit an error and could not start.\n\n" + details,
                    "Sit/Stand Timer", 0x10)   # 0x10 = error icon
            except Exception:
                pass
