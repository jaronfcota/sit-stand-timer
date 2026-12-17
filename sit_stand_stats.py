"""
Statistics data layer for the Sit/Stand Timer
=============================================

This module contains NO window/GUI code. It only knows how to record, store,
query, export and import sit/stand history. Keeping it separate means it can
be tested on its own and the charts (built later) can simply ask it questions.

It must be kept in the SAME FOLDER as sit_stand_timer.pyw.

The data model
--------------
Everything is stored as "segments": a state plus a start and end time.

    state "sit"    -- the timer was running in sit mode
    state "stand"  -- the timer was running in stand mode
    state "gray"   -- the app was open but the timer was NOT running
                      (paused, not started yet, waiting for you to press Start,
                      or the computer was asleep)

Time when the app was closed is simply not stored. A gap between two segments
therefore means "no data", which the charts draw as empty space. Gray means
"app open but nothing counted". Gray time is never added to sit or stand totals.

Segments are grouped into "sessions". A session starts when recording starts
(the "start recording" marker) and ends when recording stops or the app closes
(the "stop recording" marker). If the program crashes, the session's end is the
last time progress was saved, which is at most about a minute before the crash.

All times are stored as UTC "epoch seconds" (seconds since 1970) with a
fractional part, i.e. recorded to the second (or better). They are only
converted to local time when displayed.

Where the data lives
--------------------
A Store keeps its data in an SQLite database. The path decides where:

    Store(None)        -> in memory only. Nothing touches the disk, and the
                          data disappears when the program closes.
    Store("...\\stats.db") -> a database file on disk.

The main program only ever passes a file path after the user has given
permission to write data (see sit_stand_timer.pyw).
"""

import csv
import datetime
import os
import sqlite3

# The three things a segment can be.
STATES = ("sit", "stand", "gray")

# How often (seconds) the in-progress segment is written to the database while
# the timer runs. This is what limits how much a crash or power cut can lose.
FLUSH_SECS = 60

# Table layout. "IF NOT EXISTS" means opening an existing database is safe.
SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id       INTEGER PRIMARY KEY,
    start_ts REAL NOT NULL,        -- "start recording" marker
    end_ts   REAL NOT NULL         -- "stop recording" marker (kept up to date while running)
);
CREATE TABLE IF NOT EXISTS segments (
    id         INTEGER PRIMARY KEY,
    session_id INTEGER,            -- which session produced it (NULL for imported data)
    state      TEXT NOT NULL CHECK (state IN ('sit', 'stand', 'gray')),
    start_ts   REAL NOT NULL,
    end_ts     REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_segments_start ON segments (start_ts);
CREATE INDEX IF NOT EXISTS idx_segments_end   ON segments (end_ts);
"""


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #
def fmt_duration(seconds):
    """Format a duration for display: minutes only, never seconds.

    Rules (agreed for the statistics feature):
      * exactly zero            -> "0m"
      * under 30 seconds        -> "<1m"
      * otherwise               -> rounded to the nearest minute, as "45m"
                                   or, from one hour up, "4h 59m"
    """
    if seconds <= 0:
        return "0m"
    if seconds < 30:
        return "<1m"
    minutes = int(seconds / 60 + 0.5)          # round half up
    hours, mins = divmod(minutes, 60)
    return f"{hours}h {mins:02d}m" if hours else f"{mins}m"


def local_midnight(ts=None, days_ago=0):
    """Return the epoch time of local midnight for the day containing `ts`.

    ts       -- an epoch time (default: now)
    days_ago -- go back this many calendar days (0 = that day, 1 = the day before, ...)

    Uses the computer's local time zone, so "a day" matches the user's clock.
    """
    d = datetime.datetime.fromtimestamp(ts if ts is not None else datetime.datetime.now().timestamp())
    d = d.replace(hour=0, minute=0, second=0, microsecond=0) - datetime.timedelta(days=days_ago)
    return d.timestamp()


def _to_iso(ts):
    """Epoch seconds -> ISO-8601 UTC text such as 2026-12-16T15:30:00Z (whole seconds)."""
    dt = datetime.datetime.fromtimestamp(round(ts), datetime.timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _from_iso(text):
    """ISO-8601 text -> epoch seconds. Accepts a trailing Z, a UTC offset, or none (assumed UTC).

    Raises ValueError if the text can't be understood.
    """
    text = text.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    dt = datetime.datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt.timestamp()


# --------------------------------------------------------------------------- #
# Store: the database
# --------------------------------------------------------------------------- #
class Store:
    """Owns the SQLite database (in memory or on disk) and everything that reads or writes it."""

    def __init__(self, path=None):
        """Open the database. path=None means in-memory (nothing is written to disk)."""
        self.path = None
        self.conn = None
        self._open(path)

    # ---- opening / moving / closing -------------------------------------- #
    def _open(self, path):
        """Connect to `path` (creating the folder and file) or to a fresh in-memory database."""
        if path:
            os.makedirs(os.path.dirname(path), exist_ok=True)
        self.conn = sqlite3.connect(path or ":memory:")
        self.path = path
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    @property
    def on_disk(self):
        """True if the data is being kept in a file rather than only in memory."""
        return self.path is not None

    def attach_disk(self, path):
        """Move the in-memory data into a file on disk and keep using the file from now on.

        Called when the user grants permission to write data part-way through a
        session, so what was recorded so far this session isn't lost.

        Returns True if the data was copied exactly (row ids preserved), so a
        Recorder that is mid-recording can carry on unchanged. Returns False if
        a database file already existed at `path`: then the new data is MERGED
        into it (skipping overlaps), row ids change, and the caller must call
        Recorder.rebind() so recording continues on the new rows.
        """
        if self.on_disk:
            return True
        self.conn.commit()
        if not os.path.exists(path):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            dest = sqlite3.connect(path)
            self.conn.backup(dest)           # exact copy, ids included
            self.conn.close()
            self.conn = dest
            self.path = path
            return True
        rows = self.conn.execute(
            "SELECT state, start_ts, end_ts FROM segments ORDER BY start_ts").fetchall()
        self.conn.close()
        self._open(path)
        self.import_rows(rows)
        return False

    def detach_to_memory(self):
        """Copy the on-disk data into memory and close the file (so it can be deleted).

        Called when the user withdraws permission: the file must be released
        before it can be removed, but this session's statistics stay usable
        in memory until the program closes.
        """
        if not self.on_disk:
            return
        self.conn.commit()
        mem = sqlite3.connect(":memory:")
        self.conn.backup(mem)           # copies everything, tables and indexes included
        self.conn.close()
        self.conn = mem
        self.path = None

    def close(self):
        """Save and close the database."""
        try:
            self.conn.commit()
            self.conn.close()
        except sqlite3.Error:
            pass

    def commit(self):
        """Make pending changes permanent (a no-op for an in-memory database in practice)."""
        self.conn.commit()

    # ---- low-level writes used by Recorder ------------------------------- #
    def insert_session(self, start):
        """Create a session row (a "start recording" marker) and return its id."""
        cur = self.conn.execute("INSERT INTO sessions (start_ts, end_ts) VALUES (?, ?)", (start, start))
        return cur.lastrowid

    def update_session_end(self, session_id, end):
        """Move a session's end marker (called on every save while the app runs)."""
        self.conn.execute("UPDATE sessions SET end_ts = ? WHERE id = ?", (end, session_id))

    def insert_segment(self, session_id, state, start, end):
        """Add a segment and return its id."""
        cur = self.conn.execute(
            "INSERT INTO segments (session_id, state, start_ts, end_ts) VALUES (?, ?, ?, ?)",
            (session_id, state, start, end))
        return cur.lastrowid

    def update_segment_end(self, segment_id, end):
        """Extend (or finalize) a segment's end time."""
        self.conn.execute("UPDATE segments SET end_ts = ? WHERE id = ?", (end, segment_id))

    def delete_segment(self, segment_id):
        """Remove one segment (used to discard zero-length segments)."""
        self.conn.execute("DELETE FROM segments WHERE id = ?", (segment_id,))

    # ---- queries ---------------------------------------------------------- #
    def has_data(self):
        """True if at least one segment is stored."""
        return self.conn.execute("SELECT 1 FROM segments LIMIT 1").fetchone() is not None

    def segments_between(self, start, end):
        """Return [(state, start, end), ...] for everything overlapping [start, end].

        Segments that stick out past the range are CLIPPED to it, so callers can
        add up the durations without worrying about edges. Sorted by start time.
        """
        rows = self.conn.execute(
            "SELECT state, start_ts, end_ts FROM segments "
            "WHERE end_ts > ? AND start_ts < ? ORDER BY start_ts", (start, end)).fetchall()
        return [(s, max(a, start), min(b, end)) for s, a, b in rows]

    def totals_between(self, start, end):
        """Return {"sit": seconds, "stand": seconds, "gray": seconds} for the range [start, end]."""
        totals = {"sit": 0.0, "stand": 0.0, "gray": 0.0}
        for state, a, b in self.segments_between(start, end):
            totals[state] += b - a
        return totals

    # ---- deleting ---------------------------------------------------------- #
    def clear_all(self):
        """Delete every session and segment (the database itself stays, now empty)."""
        self.conn.execute("DELETE FROM segments")
        self.conn.execute("DELETE FROM sessions")
        self.conn.commit()

    # ---- export / import ---------------------------------------------------- #
    def export_csv(self, path):
        """Write every segment to a CSV file. Returns the number of rows written.

        Columns: state, start_utc, end_utc   (times like 2026-12-16T15:30:00Z).
        "gray" rows are included so a re-import reproduces the timeline exactly.
        Gaps (app closed) are simply the absence of rows.
        """
        self.conn.commit()
        rows = self.conn.execute(
            "SELECT state, start_ts, end_ts FROM segments ORDER BY start_ts").fetchall()
        count = 0
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["state", "start_utc", "end_utc"])
            for state, a, b in rows:
                if round(b) <= round(a):          # shorter than a second once rounded: skip
                    continue
                w.writerow([state, _to_iso(a), _to_iso(b)])
                count += 1
        return count

    def import_csv(self, path):
        """Merge a CSV file (as written by export_csv) into the database.

        Existing data is never changed or replaced. A row is skipped if it
        overlaps anything already stored (that includes exact duplicates, so
        importing the same file twice adds nothing the second time). Rows that
        can't be understood are counted and ignored.

        Returns {"added": n, "skipped_overlap": n, "invalid": n}.
        Raises ValueError if the file doesn't look like a statistics export.
        """
        good, invalid = [], 0
        with open(path, "r", newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            names = {(n or "").strip().lower(): n for n in (reader.fieldnames or [])}
            if not {"state", "start_utc", "end_utc"} <= set(names):
                raise ValueError("This doesn't look like a Sit/Stand Timer statistics file "
                                 "(expected columns: state, start_utc, end_utc).")
            for row in reader:
                try:
                    state = row[names["state"]].strip().lower()
                    start = _from_iso(row[names["start_utc"]])
                    end = _from_iso(row[names["end_utc"]])
                    if state not in STATES or end <= start:
                        raise ValueError
                    good.append((state, start, end))
                except (ValueError, KeyError, AttributeError, TypeError):
                    invalid += 1
        result = self.import_rows(good)
        result["invalid"] = invalid
        return result

    def import_rows(self, rows):
        """Insert (state, start, end) rows that don't overlap existing data.

        Returns {"added": n, "skipped_overlap": n}. Used by import_csv and by
        attach_disk when merging.
        """
        added = skipped = 0
        for state, start, end in sorted(rows, key=lambda r: r[1]):
            clash = self.conn.execute(
                "SELECT 1 FROM segments WHERE start_ts < ? AND end_ts > ? LIMIT 1",
                (end, start)).fetchone()
            if clash:
                skipped += 1
            else:
                self.insert_segment(None, state, start, end)
                added += 1
        self.conn.commit()
        return {"added": added, "skipped_overlap": skipped}


# --------------------------------------------------------------------------- #
# Recorder: turns "what the timer is doing right now" into stored segments
# --------------------------------------------------------------------------- #
class Recorder:
    """Records the timer's state over time into a Store.

    The app calls set_state() whenever the state might have changed (cheap, so
    it can be called every tick) and heartbeat() regularly. The Recorder only
    writes to the database when the state actually changes, plus a periodic
    save so a crash loses little.
    """

    def __init__(self, store, flush_secs=FLUSH_SECS):
        self.store = store
        self.flush_secs = flush_secs
        self.session_id = None     # the open session, or None when not recording
        self.seg_id = None         # the open segment's database id
        self.state = None          # the open segment's state ("sit"/"stand"/"gray")
        self.seg_start = None      # when the open segment began
        self.last_end = None       # the latest time we know the open segment lasted until
        self.last_flush = 0.0      # when we last saved progress

    @property
    def active(self):
        """True while recording (between "start recording" and "stop recording")."""
        return self.session_id is not None

    def start_session(self, now):
        """Write the "start recording" marker. Does nothing if already recording."""
        if self.active:
            return
        self.session_id = self.store.insert_session(now)
        self.state = None
        self.seg_id = None
        self.last_flush = now
        self.store.commit()

    def stop_session(self, now):
        """Close the open segment and write the "stop recording" marker."""
        if not self.active:
            return
        self._close_segment(now)
        self.store.update_session_end(self.session_id, now)
        self.store.commit()
        self.session_id = None
        self.state = None

    def set_state(self, state, now):
        """Declare what the timer is doing as of `now`. Does nothing if unchanged."""
        if not self.active or state == self.state:
            return
        self._close_segment(now)                       # finish the previous stretch...
        self.seg_id = self.store.insert_segment(self.session_id, state, now, now)  # ...start a new one
        self.state = state
        self.seg_start = now
        self.last_end = now
        self.store.commit()

    def heartbeat(self, now):
        """Note that the current state has lasted until `now`; saves to the database about once a minute."""
        if not self.active or self.seg_id is None:
            return
        self.last_end = max(now, self.seg_start)
        if now - self.last_flush >= self.flush_secs:
            self.flush(now)

    def flush(self, now=None):
        """Write the in-progress segment and session end to the database right now.

        The statistics window calls this before reading so the live, still-
        growing segment is up to date.
        """
        if not self.active:
            return
        if now is not None and self.seg_id is not None:
            self.last_end = max(now, self.seg_start)
        if self.seg_id is not None:
            self.store.update_segment_end(self.seg_id, self.last_end)
            self.store.update_session_end(self.session_id, self.last_end)
        self.store.commit()
        self.last_flush = now if now is not None else (self.last_end or self.last_flush)

    def rebind(self, now):
        """Resume recording after the Store merged into a different database file.

        Row ids from before the move no longer exist, so open a fresh session and
        continue the current state in a new segment starting at `now`. Call
        flush(now) BEFORE the move so the copied history ends exactly at `now`.
        """
        if not self.active:
            return
        state = self.state
        self.session_id = self.store.insert_session(now)
        self.seg_id = None
        self.state = None
        self.last_flush = now
        if state:
            self.set_state(state, now)
        self.store.commit()

    def record_gap(self, start, end):
        """Record that the computer was asleep (or otherwise frozen) from `start` to `end`.

        The time is stored as gray, then the previous state resumes afterwards.
        If we were already in a gray state nothing needs to change, because the
        gray segment simply keeps extending.
        """
        if not self.active or self.state is None or self.state == "gray":
            return
        prior = self.state
        start = max(start, self.seg_start)
        self.set_state("gray", start)
        self.set_state(prior, end)

    def _close_segment(self, now):
        """Finalize the open segment's end time (never earlier than its start).

        A segment that never lasted any time at all (for example "gray" for zero
        seconds, when Start is pressed the instant the app opens) is deleted
        instead of kept, so the data never fills up with empty entries.
        """
        if self.seg_id is not None:
            if now - self.seg_start <= 0:
                self.store.delete_segment(self.seg_id)
            else:
                self.store.update_segment_end(self.seg_id, now)
            self.seg_id = None
