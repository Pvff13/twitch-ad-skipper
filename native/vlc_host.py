#!/usr/bin/env python3
"""Twitch Ad Skipper's VLC helper: plays streams in one VLC window through Streamlink.

Chrome starts this program when you click a "▶ VLC" button on twitch.tv, and talks to it through
Chrome's native messaging (stdin/stdout). Nothing else can reach it: there is no network port.

- One VLC window for everything; it keeps its size while you hop, and comes back where it was.
- Next / Back / Random / Surf go through the row or list the ▶ VLC button was clicked in
  (from the extension's popup, or the Ctrl+Alt+arrow hotkeys anywhere).
- Debug log: vlc_host.log next to this file.

Only the Python standard library is used.
"""
import base64
import ctypes
import json
import logging
import os
import queue
import random
import re
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from logging.handlers import RotatingFileHandler
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE / 'vlc_host.json'
LOG_PATH = HERE / 'vlc_host.log'
NO_WINDOW = 0x08000000 if sys.platform == 'win32' else 0


# ---------------------------------------------------------------- debug log

# Anything that looks like a login secret is blanked before it reaches the log file or the page.
_SECRET_RES = [
    re.compile(r'(OAuth\s+)[A-Za-z0-9]{8,}', re.I),
    re.compile(r'("?(?:token|access_token|refresh_token|refresh|device_code|password)"?\s*[:=]\s*"?)[^"&,\s}]+', re.I),
    re.compile(r'(--http-password=)\S+'),
]


def redact(text):
    text = str(text)
    for r in _SECRET_RES:
        text = r.sub(lambda m: m.group(1) + '***', text)
    return text


class _Redact(logging.Filter):
    def filter(self, record):
        record.msg = redact(record.getMessage())
        record.args = None
        if record.exc_info and not record.exc_text:
            record.exc_text = redact(logging.Formatter().formatException(record.exc_info))
            record.exc_info = None
        return True


class _Recent(logging.Handler):
    """Last lines in memory for the page's Debug panel."""

    def __init__(self):
        super().__init__(logging.DEBUG)
        self.lines = deque(maxlen=400)
        self.n = 0

    def emit(self, record):
        self.n += 1
        self.lines.append((self.n, self.format(record)))


log = logging.getLogger('vlc_host')
RECENT = _Recent()


def setup_logging(path=LOG_PATH, console=True):
    log.setLevel(logging.DEBUG)
    log.propagate = False
    for h in list(log.handlers):
        log.removeHandler(h)
    for f in list(log.filters):
        log.removeFilter(f)
    log.addFilter(_Redact())
    fmt = logging.Formatter('%(asctime)s.%(msecs)03d %(levelname)-5s %(message)s', '%Y-%m-%d %H:%M:%S')
    handlers = [RECENT]
    try:
        handlers.append(RotatingFileHandler(path, maxBytes=2_000_000, backupCount=1, encoding='utf-8'))
    except OSError as e:
        pass
    for h in handlers:
        h.setFormatter(fmt)
        log.addHandler(h)
    if console:
        c = logging.StreamHandler(sys.stdout)
        c.setLevel(logging.INFO)
        c.setFormatter(logging.Formatter('[vlc_host] %(message)s'))
        log.addHandler(c)


def _excepthook(args):
    log.error(f'crash in thread {args.thread.name if args.thread else "?"}',
              exc_info=(args.exc_type, args.exc_value, args.exc_traceback))


threading.excepthook = _excepthook

DEFAULTS = {
    'quality': 'best',
    'low_latency': False,
    'surf_seconds': 25,
    'clip_seconds': 60,      # Ctrl+Alt+C clip length
    'seek_seconds': 10,      # Ctrl+Alt+, and Ctrl+Alt+. jump
    'rewind_minutes': 30,    # how far back you can rewind (kept on disk in %TEMP%)
    'clips_dir': '',         # empty = Videos\Twitch Clips
    'ffmpeg': '',            # empty = the one that comes with Streamlink
    'dock_bar': True,        # control bar stuck to the VLC window
    'dock_chat': 'off',      # Twitch chat next to VLC: off / left / right
    'audio_focus': True,     # with several VLC windows: only the active one plays sound
    'chat_width': 340,       # remembered when you drag the chat window wider or narrower
    'buttons': None,         # your rewind / forward / clip buttons (sent by the extension)
    'vlc': '',          # leave empty to auto-detect
    'streamlink': '',   # leave empty to auto-detect
}


# ---------------------------------------------------------------- config

class Config:
    def __init__(self, path=CONFIG_PATH):
        self.path = path
        self.lock = threading.Lock()
        self.data = dict(DEFAULTS)
        try:
            self.data.update(json.loads(path.read_text('utf-8')))
        except FileNotFoundError:
            pass
        except Exception as e:
            log.warning(f'could not read {path.name}: {e} (using defaults)')

    def get(self, key):
        with self.lock:
            return self.data.get(key, DEFAULTS.get(key))

    def update(self, **kw):
        with self.lock:
            self.data.update(kw)
            try:
                self.path.write_text(json.dumps(self.data, indent=2), 'utf-8')
            except OSError as e:
                log.warning(f'could not save config: {e}')



class _KillOnExit:
    """Windows job objects: Streamlink and everything it starts die with the helper, and each
    Streamlink can be ended together with its own child processes (job_for / end_job)."""

    def __init__(self):
        self.job = None
        self.EXT = None
        if sys.platform != 'win32':
            return
        try:
            import ctypes.wintypes as wt
            k32 = ctypes.WinDLL('kernel32', use_last_error=True)

            class IO(ctypes.Structure):
                _fields_ = [(n, ctypes.c_ulonglong) for n in
                            ('r', 'w', 'o', 'rb', 'wb', 'ob')]

            class BASIC(ctypes.Structure):
                _fields_ = [('PerProcessUserTimeLimit', ctypes.c_int64), ('PerJobUserTimeLimit', ctypes.c_int64),
                            ('LimitFlags', wt.DWORD), ('MinimumWorkingSetSize', ctypes.c_size_t),
                            ('MaximumWorkingSetSize', ctypes.c_size_t), ('ActiveProcessLimit', wt.DWORD),
                            ('Affinity', ctypes.c_size_t), ('PriorityClass', wt.DWORD), ('SchedulingClass', wt.DWORD)]

            class EXT(ctypes.Structure):
                _fields_ = [('Basic', BASIC), ('Io', IO), ('ProcessMemoryLimit', ctypes.c_size_t),
                            ('JobMemoryLimit', ctypes.c_size_t), ('PeakProcessMemoryUsed', ctypes.c_size_t),
                            ('PeakJobMemoryUsed', ctypes.c_size_t)]

            k32.CreateJobObjectW.restype = wt.HANDLE
            job = k32.CreateJobObjectW(None, None)
            info = EXT()
            info.Basic.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if job and k32.SetInformationJobObject(wt.HANDLE(job), 9, ctypes.byref(info), ctypes.sizeof(info)):
                self.job, self.k32, self.EXT = job, k32, EXT
        except Exception as e:
            log.info(f'could not set up process cleanup: {e}')

    def add(self, proc):
        if self.job:
            import ctypes.wintypes as wt
            self.k32.AssignProcessToJobObject(wt.HANDLE(self.job), wt.HANDLE(int(proc._handle)))

    def job_for(self, proc):
        """A job of its own for proc: everything proc starts later is in it too."""
        if not self.EXT:
            return None
        import ctypes.wintypes as wt
        job = self.k32.CreateJobObjectW(None, None)
        info = self.EXT()
        info.Basic.LimitFlags = 0x2000
        if job and self.k32.SetInformationJobObject(wt.HANDLE(job), 9, ctypes.byref(info), ctypes.sizeof(info)) \
                and self.k32.AssignProcessToJobObject(wt.HANDLE(job), wt.HANDLE(int(proc._handle))):
            return job
        return None

    def end_job(self, job):
        if job:
            import ctypes.wintypes as wt
            self.k32.TerminateJobObject(wt.HANDLE(job), 1)
            self.k32.CloseHandle(wt.HANDLE(job))


KILL_ON_EXIT = _KillOnExit()


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def find_vlc(cfg):
    for c in [cfg.get('vlc'), shutil.which('vlc'),
              r'C:\Program Files\VideoLAN\VLC\vlc.exe', r'C:\Program Files (x86)\VideoLAN\VLC\vlc.exe']:
        if c and Path(c).is_file():
            return c
    return None


def find_streamlink(cfg):
    for c in [cfg.get('streamlink'), shutil.which('streamlink'),
              str(Path.home() / 'AppData/Local/Programs/Streamlink/bin/streamlink.exe'),
              r'C:\Program Files\Streamlink\bin\streamlink.exe']:
        if c and Path(c).is_file():
            return c
    return None


class VlcWindow:
    """Remembers where the VLC window was and how big, and puts it back there when VLC reopens.

    Windows only. Full screen, maximised and minimised states are not saved (those are temporary);
    a saved spot that is no longer on any monitor is ignored.
    """

    def __init__(self, cfg, key='vlc_window'):
        self.cfg = cfg
        self.key = key            # each VLC window remembers its own spot
        self.fallback = None      # where to open if this window has no saved spot yet (set by Windows)
        self.ok = sys.platform == 'win32'
        if not self.ok:
            return
        import ctypes.wintypes as wt
        self.wt = wt
        self.u32 = ctypes.WinDLL('user32', use_last_error=True)
        try:   # real pixel coordinates even on scaled (125%/150%) displays
            self.u32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        except Exception:
            pass
        self.u32.MonitorFromRect.restype = wt.HANDLE
        self.u32.MonitorFromWindow.restype = wt.HANDLE
        self.ENUM = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def find(self, pid):
        """VLC's main window: the biggest visible, titled, top-level window of that process."""
        wt, u = self.wt, self.u32
        best = [None, 0]

        def cb(hwnd, _):
            p = wt.DWORD()
            u.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
            if p.value == pid and u.IsWindowVisible(hwnd) and not u.GetWindow(hwnd, 4) and u.GetWindowTextLengthW(hwnd):
                r = self.rect(hwnd)
                area = (r[2] * r[3]) if r else 0
                if area > best[1]:
                    best[0], best[1] = hwnd, area
            return True
        u.EnumWindows(self.ENUM(cb), 0)
        return best[0]

    def rect(self, hwnd):
        r = self.wt.RECT()
        if not self.u32.GetWindowRect(hwnd, ctypes.byref(r)):
            return None
        return [r.left, r.top, r.right - r.left, r.bottom - r.top]

    def frame(self, hwnd):
        """The part of the window you can see. On Windows 10/11 most windows (VLC, Firefox) have an
        invisible resize border of a few pixels around it, which rect() includes."""
        r = self.wt.RECT()
        try:
            if ctypes.windll.dwmapi.DwmGetWindowAttribute(self.wt.HWND(hwnd), 9, ctypes.byref(r), ctypes.sizeof(r)) == 0 \
                    and r.right > r.left:                       # 9 = DWMWA_EXTENDED_FRAME_BOUNDS
                return [r.left, r.top, r.right - r.left, r.bottom - r.top]
        except Exception:
            pass
        return self.rect(hwnd)

    def place_frame(self, hwnd, want):
        """The window spot (for SetWindowPos) that puts the window's visible part at want."""
        r, f = self.rect(hwnd), self.frame(hwnd)
        if not (r and f):
            return want
        dl, dt = f[0] - r[0], f[1] - r[1]
        dr, db = (r[0] + r[2]) - (f[0] + f[2]), (r[1] + r[3]) - (f[1] + f[3])
        return [want[0] - dl, want[1] - dt, want[2] + dl + dr, want[3] + dt + db]

    def _monitor_rect(self, hwnd):
        class MONITORINFO(ctypes.Structure):
            _fields_ = [('cbSize', self.wt.DWORD), ('rcMonitor', self.wt.RECT), ('rcWork', self.wt.RECT), ('dwFlags', self.wt.DWORD)]
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(mi)
        mon = self.u32.MonitorFromWindow(hwnd, 2)
        if not mon or not self.u32.GetMonitorInfoW(self.wt.HANDLE(mon), ctypes.byref(mi)):
            return None
        m = mi.rcMonitor
        return [m.left, m.top, m.right - m.left, m.bottom - m.top]

    def _monitor_info(self, hwnd):
        class MONITORINFO(ctypes.Structure):
            _fields_ = [('cbSize', self.wt.DWORD), ('rcMonitor', self.wt.RECT), ('rcWork', self.wt.RECT), ('dwFlags', self.wt.DWORD)]
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(mi)
        mon = self.u32.MonitorFromWindow(hwnd, 2)
        if not mon or not self.u32.GetMonitorInfoW(self.wt.HANDLE(mon), ctypes.byref(mi)):
            return None
        return mi

    def work_rect(self, hwnd):
        """The usable part of the window's monitor (without the taskbar)."""
        mi = self._monitor_info(hwnd)
        if not mi:
            return None
        w = mi.rcWork
        return [w.left, w.top, w.right - w.left, w.bottom - w.top]

    CHAT_TITLE = 'Twitch chat (VLC)'

    @classmethod
    def is_chat_title(cls, title, login=None):
        """Chrome: "Twitch chat (VLC) - <login>"; Firefox puts the site first on pop-up windows:
        "https://www.twitch.tv - Twitch chat (VLC) - <login> — Mozilla Firefox"."""
        t = title.lower()
        if t.startswith(('https://', 'http://')) and ' - ' in t:
            t = t.split(' - ', 1)[1]
        prefix = (f'{cls.CHAT_TITLE} - {login}' if login else cls.CHAT_TITLE).lower()
        # the whole name: chat for "bob" isn't chat for "bobby"
        return t.startswith(prefix) and (len(t) == len(prefix) or not (t[len(prefix)].isalnum() or t[len(prefix)] == '_'))

    def find_chat(self, login=None):
        """The browser window with Twitch's pop-out chat that the extension opened for VLC
        (for that channel, if given)."""
        wt, u = self.wt, self.u32
        found = [None]
        buf = ctypes.create_unicode_buffer(256)

        def cb(hwnd, _):
            if u.GetWindowTextW(hwnd, buf, 256) and self.is_chat_title(buf.value, login) and not u.GetWindow(hwnd, 4):
                found[0] = hwnd
                return False
            return True
        u.EnumWindows(self.ENUM(cb), 0)
        return found[0]

    def fullscreen_monitor(self, pid):
        """The monitor VLC is full screen on (any visible VLC window covering it), else None."""
        wt, u = self.wt, self.u32
        found = [None]

        def cb(hwnd, _):
            p = wt.DWORD()
            u.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
            if p.value == pid and u.IsWindowVisible(hwnd) and not u.IsIconic(hwnd):
                r, mi = self.rect(hwnd), self._monitor_info(hwnd)
                if r and mi:
                    m = mi.rcMonitor
                    mon = [m.left, m.top, m.right - m.left, m.bottom - m.top]
                    if r[2] >= mon[2] and r[3] >= mon[3] and abs(r[0] - mon[0]) <= 2 and abs(r[1] - mon[1]) <= 2:
                        found[0] = mon
                        return False
            return True
        u.EnumWindows(self.ENUM(cb), 0)
        return found[0]

    def normal_rect(self, hwnd):
        """Window spot if it's a normal window (not minimised, maximised or full screen), else None."""
        if self.u32.IsIconic(hwnd) or self.u32.IsZoomed(hwnd):
            return None
        r = self.rect(hwnd)
        if not r or r[2] < 120 or r[3] < 80:
            return None
        mon = self._monitor_rect(hwnd)
        if mon and abs(r[2] - mon[2]) <= 2 and abs(r[3] - mon[3]) <= 2:
            return None                       # full screen
        return r

    def on_screen(self, r):
        wt = self.wt
        rc = wt.RECT(r[0], r[1], r[0] + r[2], r[1] + r[3])
        return bool(self.u32.MonitorFromRect(ctypes.byref(rc), 0))   # MONITOR_DEFAULTTONULL

    def restore(self, hwnd):
        saved = self.cfg.get(self.key)
        if not (isinstance(saved, list) and len(saved) == 4 and all(isinstance(v, int) for v in saved)):
            saved = self.fallback() if self.fallback else None
            if not saved:
                return False
        if not self.on_screen(saved):
            log.info(f'vlc window: saved spot {saved} is not on any screen now, leaving VLC where it opened')
            return False
        if self.u32.IsZoomed(hwnd) or self.u32.IsIconic(hwnd):
            self.u32.ShowWindow(hwnd, 9)      # SW_RESTORE
        ok = self.u32.SetWindowPos(hwnd, None, saved[0], saved[1], saved[2], saved[3], 0x0004 | 0x0010)  # NOZORDER|NOACTIVATE
        log.debug(f'vlc window: put back at {saved} ({"ok" if ok else "failed"})')
        return bool(ok)

    def follow(self, proc, first_play):
        """Runs while VLC is open: put the window back, then keep saving where you move/resize it."""
        if not self.ok:
            return
        hwnd = None
        for _ in range(80):                   # VLC's window shows up a moment after the process starts
            if proc.poll() is not None:
                return
            hwnd = self.find(proc.pid)
            if hwnd:
                break
            time.sleep(0.1)
        if not hwnd:
            log.debug('vlc window: not found, size will not be remembered this time')
            return
        self.restore(hwnd)
        first_play.wait(30)                   # put it back once more when the first video starts
        time.sleep(1.0)
        self.restore(hwnd)
        last, seen = self.cfg.get(self.key), None
        while proc.poll() is None:
            time.sleep(1.0)
            try:
                if not self.u32.IsWindow(hwnd):
                    hwnd = self.find(proc.pid)
                    if not hwnd:
                        continue
                r = self.normal_rect(hwnd)
            except Exception:
                continue
            if r and r == seen and r != last:  # unchanged for a second: you're done moving it
                self.cfg.update(**{self.key: r})
                last = r
                log.debug(f'vlc window: remembered {r}')
            seen = r


BUFFER_ROOT = Path(os.environ.get('TEMP') or HERE) / 'twitch-vlc-buffer'
TS_PACKET = 188


def find_ffmpeg(cfg):
    sl = find_streamlink(cfg)
    for c in [cfg.get('ffmpeg'), sl and str(Path(sl).resolve().parent.parent / 'ffmpeg' / 'ffmpeg.exe'),
              shutil.which('ffmpeg')]:
        if c and Path(c).is_file():
            return c
    return None


def clean_old_buffers():
    """Recordings left behind by a helper that was killed (not touched for 10 minutes)."""
    if not BUFFER_ROOT.is_dir():
        return
    for d in BUFFER_ROOT.iterdir():
        try:
            if time.time() - d.stat().st_mtime > 600:
                shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass


class Recorder:
    """Keeps the last few minutes of one stream on disk, so it can be rewound and clipped.

    Streamlink writes the stream (MPEG-TS, ads already removed) to our pipe. It's stored in 8 MB
    pieces; pieces older than the rewind time are deleted. Every place a Twitch video chunk starts
    (a PAT packet, about every 2 s) is noted with the time it arrived, so playback and clips can
    start on a clean picture at any point.
    """
    PIECE = 8 * 1024 * 1024

    def __init__(self, proc, login, keep_seconds, keep_bytes=3 * 1024 ** 3):
        self.proc, self.login = proc, login
        self.keep_seconds, self.keep_bytes = keep_seconds, keep_bytes
        self.dir = BUFFER_ROOT / f'{os.getpid()}-{login}-{secrets.token_hex(3)}'
        self.dir.mkdir(parents=True, exist_ok=True)
        self.pieces = deque()     # [start offset, path, size, arrival time of start]
        self.index = deque()      # (arrival time, offset) of chunk starts
        self.size = 0             # bytes received so far (offsets are counted from the stream start)
        self.cond = threading.Condition()
        self.done = False
        self.first_data = threading.Event()
        self._out = None
        self._dead = []           # pieces to delete (a reader may still have them open)
        threading.Thread(target=self._read, daemon=True, name=f'rec-{login}').start()

    # -- writing
    def _read(self):
        tail = b''                # partial TS packet carried between reads, for finding chunk starts
        try:
            while True:
                data = self.proc.stdout.read1(256 * 1024) if hasattr(self.proc.stdout, 'read1') else self.proc.stdout.read(65536)
                if not data:
                    break
                now = time.time()
                scan = tail + data
                start = self.size - len(tail)
                last_mark = self.index[-1][0] if self.index else 0
                for i in range(0, len(scan) - 3, TS_PACKET):
                    if scan[i] == 0x47 and (scan[i + 1] & 0x40) and ((scan[i + 1] & 0x1F) << 8 | scan[i + 2]) == 0:
                        if now - last_mark >= 0.5 or not self.index:
                            with self.cond:
                                self.index.append((now, start + i))
                            last_mark = now
                cut = len(scan) - (len(scan) % TS_PACKET)
                tail = scan[cut:]
                self._write(data, now)
                self.first_data.set()
        except (OSError, ValueError):
            pass
        finally:
            with self.cond:
                self.done = True
                self.cond.notify_all()
            if self._out:
                self._out.close()
            self.first_data.set()

    def _write(self, data, now):
        with self.cond:
            if not self.pieces or self.pieces[-1][2] >= self.PIECE:
                if self._out:
                    self._out.close()
                path = self.dir / f'{self.size:014d}.ts'
                self._out = open(path, 'wb')
                self.pieces.append([self.size, path, 0, now])
            self._out.write(data)
            self._out.flush()
            self.pieces[-1][2] += len(data)
            self.size += len(data)
            self._trim(now)
            self.cond.notify_all()

    def _trim(self, now):
        while len(self.pieces) > 2 and (now - self.pieces[1][3] > self.keep_seconds
                                        or self.size - self.pieces[1][0] > self.keep_bytes):
            self._dead.append(self.pieces.popleft()[1])
        first = self.pieces[0][0]
        while self.index and self.index[0][1] < first:
            self.index.popleft()
        self._dead = [p for p in self._dead if not self._unlink(p)]

    @staticmethod
    def _unlink(path):
        try:
            path.unlink(missing_ok=True)
            return True
        except OSError:
            return False

    # -- reading
    @property
    def first_offset(self):
        with self.cond:
            return self.pieces[0][0] if self.pieces else 0

    def read(self, offset, n, timeout=1.0):
        """Up to n bytes from offset; waits for more while the stream is live. b'' = ended."""
        with self.cond:
            if offset >= self.size and not self.done:
                self.cond.wait(timeout)
            if offset >= self.size:
                return None if not self.done else b''
            offset = max(offset, self.pieces[0][0])
            for start, path, size, _ in self.pieces:
                if start <= offset < start + size:
                    break
            want = min(n, start + size - offset)
        with open(path, 'rb') as f:
            f.seek(offset - start)
            return f.read(want)

    def offset_at(self, t):
        """Chunk start at or before time t (the earliest one if t is before the buffer)."""
        with self.cond:
            best = self.index[0][1] if self.index else self.first_offset
            for ts, off in self.index:
                if ts > t:
                    break
                best = off
            return best

    def offset_after(self, t):
        with self.cond:
            for ts, off in self.index:
                if ts >= t:
                    return off
            return self.size

    def time_at(self, offset):
        with self.cond:
            best = self.index[0][0] if self.index else time.time()
            for ts, off in self.index:
                if off > offset:
                    break
                best = ts
            return best

    def live_offset(self):
        with self.cond:
            return self.index[-1][1] if self.index else self.first_offset

    def span(self):
        """(earliest, latest) arrival times that can be played."""
        with self.cond:
            if not self.index:
                return (time.time(), time.time())
            return (self.index[0][0], self.index[-1][0])

    def copy(self, start, end, dest):
        with open(dest, 'wb') as out:
            pos = start
            while pos < end:
                chunk = self.read(pos, min(1024 * 1024, end - pos), timeout=0)
                if not chunk:
                    break
                out.write(chunk)
                pos += len(chunk)
        return pos - start

    def close(self):
        with self.cond:
            self.done = True
            self.cond.notify_all()
        threading.Thread(target=self._remove, daemon=True).start()

    def _remove(self):
        for _ in range(20):                    # VLC may still be reading the last piece for a moment
            shutil.rmtree(self.dir, ignore_errors=True)
            if not self.dir.exists():
                return
            time.sleep(1)


class StreamServer:
    """Hands VLC the recording from any point, then keeps following the live stream."""

    def __init__(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        self.recorders = {}                    # id -> Recorder
        self.sent = {}                         # id -> bytes position VLC has read up to
        server = self

        class H(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.0'

            def log_message(self, *a):
                pass

            def do_GET(self):
                m = re.match(r'^/s/(\w+)/(\d+)', self.path)
                rec = m and server.recorders.get(m.group(1))
                if not rec:
                    self.send_error(404)
                    return
                pos = int(m.group(2))
                self.send_response(200)
                self.send_header('Content-Type', 'video/mp2t')
                self.end_headers()
                try:
                    while True:
                        data = rec.read(pos, 256 * 1024)
                        if data is None:
                            continue           # live: nothing new yet
                        if not data:
                            break              # stream over and everything sent
                        self.wfile.write(data)
                        pos += len(data)
                        server.sent[m.group(1)] = pos
                except (OSError, ValueError):
                    pass                       # VLC moved on (hop, rewind) or closed

        self.http = ThreadingHTTPServer(('127.0.0.1', 0), H)
        self.http.daemon_threads = True
        self.port = self.http.server_address[1]
        threading.Thread(target=self.http.serve_forever, daemon=True, name='stream-server').start()

    def add(self, rec):
        rid = secrets.token_hex(6)
        self.recorders[rid] = rec
        return rid

    def remove(self, rid):
        self.recorders.pop(rid, None)
        self.sent.pop(rid, None)

    def url(self, rid, offset):
        return f'http://127.0.0.1:{self.port}/s/{rid}/{offset}?n={secrets.token_hex(3)}'


class Player:
    """One long-lived VLC (controlled over its local HTTP interface) + one Streamlink per channel.

    Streamlink writes the stream to a Recorder (rewind + clips); VLC plays it from our local
    StreamServer. Hop: start Streamlink for the new channel, wait until it has found the stream,
    switch VLC to it, and only then stop the previous one, so the VLC window stays put.
    """

    def __init__(self, cfg, slot=1):
        self.cfg = cfg
        self.slot = slot
        self.muted = False
        self.saved_volume = 256   # VLC's 100 %
        self.lock = threading.Lock()
        self.vlc = None
        self.vlc_port = 0
        self.vlc_pw = ''
        self.sl = None            # running Streamlink process for the current channel
        self.rec = None           # its Recorder
        self.rid = None           # its id on the StreamServer
        self.session = None       # (offset VLC was started at, arrival time of that offset)
        self.current = None       # stream dict being played
        self.pending = None       # stream dict being started
        self.gen = 0              # hop counter, so a slow old hop can't override a newer one
        self.state = 'idle'       # idle | starting | playing | error
        self.message = ''
        self.clip_note = ''
        self.log = deque(maxlen=40)
        self.started_at = 0.0
        self.last = None
        self.vlc_window = VlcWindow(cfg, 'vlc_window' if slot == 1 else f'vlc_window_{slot}')
        self.vlc_first_play = threading.Event()
        self.server = StreamServer()
        clean_old_buffers()

    @property
    def preroll(self):
        """Seconds of ads Streamlink has filtered on the current stream (no picture during them)."""
        return getattr(self.sl, 'ad_total', 0.0) if self.sl else 0.0

    # -- VLC

    def _vlc_request(self, **params):
        query = urllib.parse.urlencode(params, doseq=True)
        req = urllib.request.Request(f'http://127.0.0.1:{self.vlc_port}/requests/status.json?{query}', headers={
            'Authorization': 'Basic ' + base64.b64encode(f':{self.vlc_pw}'.encode()).decode()})
        try:
            with urllib.request.urlopen(req, timeout=3) as r:
                res = json.load(r)
        except Exception as e:
            if params:
                log.warning(f'vlc command {params.get("command")} failed: {e!r}')
            raise
        if params:
            log.debug(f'vlc {params.get("command")} -> state {res.get("state")}')
        return res

    def vlc_alive(self):
        return self.vlc is not None and self.vlc.poll() is None

    def _ensure_vlc(self):
        if self.vlc_alive():
            return
        exe = find_vlc(self.cfg)
        if not exe:
            raise RuntimeError('VLC not found - install it or set "vlc" in vlc_host.json')
        self.vlc_port, self.vlc_pw = free_port(), secrets.token_hex(8)
        log.info(f'starting VLC: {exe} (control port {self.vlc_port})')
        self.vlc = subprocess.Popen([
            # --no-qt-video-autoresize: keep the window the size you made it when hopping
            # (VLC otherwise resizes to each new stream's resolution, e.g. near full screen for 1080p)
            exe, '--no-one-instance', '--no-qt-privacy-ask', '--qt-continue=0', '--no-qt-video-autoresize',
            '--extraintf=http', '--http-host=127.0.0.1', f'--http-port={self.vlc_port}',
            f'--http-password={self.vlc_pw}', '--network-caching=1500'])
        # put the window back where it was last time, and keep remembering it
        self.vlc_first_play = threading.Event()
        threading.Thread(target=self.vlc_window.follow, args=(self.vlc, self.vlc_first_play),
                         daemon=True, name='vlc-window').start()
        for _ in range(60):
            try:
                self._vlc_request()
                log.info('VLC is up')
                return
            except Exception:
                if self.vlc.poll() is not None:
                    raise RuntimeError(f'VLC closed right after starting (exit code {self.vlc.returncode})')
                time.sleep(0.25)
        raise RuntimeError('VLC started but its control interface did not answer')

    def _vlc_play(self, rid, offset, stream):
        title = f'{stream["name"]} - {stream.get("title", "")}'[:200]
        self._vlc_request(command='pl_empty')
        self._vlc_request(command='in_play', input=self.server.url(rid, offset),
                          option=f':meta-title={title}', name=title)
        self.session = (offset, self.rec.time_at(offset) if self.rec and rid == self.rid else time.time(), time.time())

    # -- Streamlink

    def _start_streamlink(self, stream):
        exe = find_streamlink(self.cfg)
        if not exe:
            raise RuntimeError('Streamlink not found - install it or set "streamlink" in vlc_host.json')
        quality = self.cfg.get('quality') or 'best'
        args = [exe, '--stdout']
        if self.cfg.get('low_latency'):
            args += ['--twitch-low-latency']
        args += [f'https://www.twitch.tv/{stream["login"]}', f'{quality},best' if quality != 'best' else 'best']
        log.info('starting streamlink: ' + subprocess.list2cmdline(args[1:]))
        proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                                creationflags=NO_WINDOW, bufsize=0)
        proc.login = stream['login']
        KILL_ON_EXIT.add(proc)
        proc.job = KILL_ON_EXIT.job_for(proc)   # so stopping it also ends anything it started
        ready = threading.Event()
        threading.Thread(target=self._read_log, args=(proc, ready), daemon=True, name=f'sl-{proc.login}').start()
        keep = max(1, min(240, int(self.cfg.get('rewind_minutes') or 30))) * 60
        rec = Recorder(proc, stream['login'], keep)
        threading.Thread(target=lambda: (rec.first_data.wait(), ready.set()), daemon=True).start()
        return proc, rec, ready

    def _read_log(self, proc, ready):
        for raw in proc.stderr:
            line = raw.decode('utf-8', 'replace').rstrip()
            if not line:
                continue
            self.log.append(line)
            low = line.lower()
            log.log(logging.WARNING if 'error' in low or 'warning' in low else logging.DEBUG,
                    f'[streamlink {proc.login}] {line}')
            if 'opening stream' in low or 'writing stream to output' in low:
                proc.serving = True
                ready.set()
            # ad notes belong to this process; status() shows them while it is the current one
            m = re.search(r'advertisement break of (\d+(?:\.\d+)?) second', low)
            if 'pre-roll' in low:
                proc.ad_note, secs = 'Streamlink is skipping a pre-roll ad (no picture until it ends)', 30.0
            elif m:
                proc.ad_note, secs = f'Streamlink is filtering a {m.group(1)} s ad break', float(m.group(1))
            else:
                continue
            proc.ad_until = time.time() + secs
            proc.ad_total = getattr(proc, 'ad_total', 0.0) + secs
            log.info(f'{proc.login}: {proc.ad_note}')
        try:
            code = proc.wait(5)
        except subprocess.TimeoutExpired:
            code = '?'
        log.debug(f'streamlink for {proc.login} exited (code {code})')
        ready.set()  # process ended

    def _stop(self, proc, rec=None, rid=None):
        if proc:
            job, proc.job = getattr(proc, 'job', None), None
            if job:
                KILL_ON_EXIT.end_job(job)      # Streamlink and anything it started (it may be a launcher)
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(3)
                except subprocess.TimeoutExpired:
                    proc.kill()
        if rid:
            self.server.remove(rid)
        if rec:
            rec.close()

    # -- public

    def play(self, stream):
        with self.lock:
            self.gen += 1
            gen = self.gen
            self.pending = stream
            self.state, self.message = 'starting', f'Opening {stream["name"]}…'
        log.info(f'hop #{gen} -> {stream["login"]} ({stream.get("viewers", "?")} viewers, {stream.get("game") or "no category"})')
        threading.Thread(target=self._hop, args=(stream, gen), daemon=True, name=f'hop-{gen}').start()

    def _hop(self, stream, gen):
        proc = rec = rid = None
        t0 = time.time()
        try:
            self._ensure_vlc()
            proc, rec, ready = self._start_streamlink(stream)
            if not ready.wait(25):
                log.warning(f'hop #{gen}: streamlink did not open the stream within 25 s')
            with self.lock:
                if gen != self.gen:          # user already hopped on
                    log.info(f'hop #{gen} to {stream["login"]} dropped: a newer hop (#{self.gen}) replaced it')
                    self._stop(proc, rec)
                    return
                if not (getattr(proc, 'serving', False) or rec.size) or (proc.poll() is not None and not rec.size):
                    tail = [l for l in list(self.log)[-4:] if 'error' in l.lower()]
                    raise RuntimeError(tail[-1] if tail else 'Streamlink did not start the stream (channel offline?)')
                rid = self.server.add(rec)
                old = (self.sl, self.rec, self.rid)
                self.sl, self.rec, self.rid = proc, rec, rid
                self._vlc_play(rid, 0, stream)
                self.vlc_first_play.set()
                self.current, self.pending = stream, None
                self.last = stream
                self.state, self.message = 'playing', ''
                self.started_at = time.time()
            log.info(f'hop #{gen}: playing {stream["login"]} after {time.time() - t0:.1f} s')
            self._stop(*old)
        except Exception as e:
            log.warning(f'hop #{gen} to {stream["login"]} failed after {time.time() - t0:.1f} s: {e}',
                        exc_info=not isinstance(e, RuntimeError))
            self._stop(proc, rec, rid)
            with self.lock:
                if gen == self.gen:
                    self.pending = None
                    self.state, self.message = 'error', f'{stream["name"]}: {e}'

    def stop(self):
        if self.current or self.pending:
            log.info('stopped playing')
        with self.lock:
            self.gen += 1
            old = (self.sl, self.rec, self.rid)
            self.sl = self.rec = self.rid = self.session = None
            self.current = self.pending = None
            self.state, self.message = 'idle', ''
        if self.vlc_alive():
            try:
                self._vlc_request(command='pl_stop')
            except Exception:
                pass
        self._stop(*old)

    def shutdown(self):
        self.stop()

    def set_muted(self, on):
        """Silence this VLC window (or give its sound back) - used when another window is active."""
        if on == self.muted or not self.vlc_alive():
            return
        try:
            if on:
                vol = self._vlc_request().get('volume')
                if isinstance(vol, (int, float)) and vol > 0:
                    self.saved_volume = int(vol)
                self._vlc_request(command='volume', val=0)
            else:
                self._vlc_request(command='volume', val=self.saved_volume)
            self.muted = on
        except Exception as e:
            log.debug(f'window {self.slot}: {"mute" if on else "unmute"} failed: {e!r}')

    # -- rewind / clips

    def watch_time(self):
        """Arrival time of what's on screen now (what 'live' was when it arrived)."""
        rec, session = self.rec, self.session
        if not rec or not session:
            return None
        offset, start_t, began = session
        t = None
        try:
            st = self._vlc_request()
            vt = st.get('time')
            if st.get('state') in ('playing', 'paused') and isinstance(vt, (int, float)) and 0 <= vt <= time.time() - began + 5:
                t = start_t + vt
        except Exception:
            pass
        if t is None:                          # fall back on how far VLC has read, minus its buffer
            t = rec.time_at(self.server.sent.get(self.rid, offset)) - 2.0
        lo, hi = rec.span()
        return min(max(t, lo), hi)

    def seek(self, seconds):
        """Jump back (negative) or forward from what's on screen; forward past live goes live."""
        rec = self.rec
        if not rec or self.state != 'playing':
            raise ValueError('nothing is playing')
        now_t = self.watch_time()
        lo, hi = rec.span()
        target = now_t + seconds
        if seconds > 0 and target >= hi - 2:
            return self.live()
        target = max(target, lo)
        off = rec.offset_at(target)
        log.info(f'seek {seconds:+d} s: from {hi - now_t:.0f} s behind live to {hi - rec.time_at(off):.0f} s behind')
        with self.lock:
            self._vlc_play(self.rid, off, self.current)
        return {'behind': round(hi - rec.time_at(off))}

    def rewind(self, seconds=None):
        return self.seek(-abs(int(seconds or self.cfg.get('seek_seconds') or 10)))

    def forward(self, seconds=None):
        return self.seek(abs(int(seconds or self.cfg.get('seek_seconds') or 10)))

    def max_clip(self):
        """A clip can be as long as what's kept for rewinding."""
        return max(5, int(self.cfg.get('rewind_minutes') or 30) * 60)

    def live(self):
        rec = self.rec
        if not rec or self.state != 'playing':
            raise ValueError('nothing is playing')
        off = rec.live_offset()
        log.info('back to live')
        with self.lock:
            self._vlc_play(self.rid, off, self.current)
        return {'behind': 0}

    def clip(self, seconds=None):
        """Save the last `seconds` up to what's on screen as an .mp4 (in the background)."""
        seconds = max(5, min(self.max_clip(), int(seconds or self.cfg.get('clip_seconds') or 60)))
        rec, stream = self.rec, self.current
        if not rec or not stream:
            raise ValueError('nothing is playing')
        end_t = self.watch_time()
        lo, _ = rec.span()
        start, end = rec.offset_at(end_t - seconds), rec.offset_after(end_t)
        got = round(end_t - max(lo, rec.time_at(start)))
        folder = Path(self.cfg.get('clips_dir') or (Path.home() / 'Videos' / 'Twitch Clips'))
        folder.mkdir(parents=True, exist_ok=True)
        who = stream['name'] if re.fullmatch(r'\S{1,25}', stream.get('name') or '') else stream['login']
        name = re.sub(r'[^\w\- ]+', '', f'{who} {time.strftime("%Y-%m-%d %H-%M-%S")}').strip()
        self.clip_note = f'Saving a {got} s clip…'
        threading.Thread(target=self._save_clip, args=(rec, start, end, folder, name), daemon=True, name='clip').start()
        return {'seconds': got, 'folder': str(folder)}

    def _save_clip(self, rec, start, end, folder, name):
        ts = folder / f'{name}.ts'
        try:
            n = rec.copy(start, end, ts)
            if not n:
                raise RuntimeError('nothing recorded yet')
            ffmpeg = find_ffmpeg(self.cfg)
            if not ffmpeg:
                self.clip_note = f'Saved {ts.name} (ffmpeg not found, so not converted to .mp4)'
                log.warning(f'clip: ffmpeg not found, kept {ts}')
                return
            mp4 = folder / f'{name}.mp4'
            r = subprocess.run([ffmpeg, '-hide_banner', '-loglevel', 'error', '-y', '-fflags', '+genpts', '-i', str(ts),
                                '-map', '0:v?', '-map', '0:a?', '-c', 'copy', '-movflags', '+faststart', str(mp4)],
                               capture_output=True, text=True, timeout=300, creationflags=NO_WINDOW)
            if r.returncode != 0 or not mp4.exists() or mp4.stat().st_size == 0:
                self.clip_note = f'Saved {ts.name} (converting to .mp4 failed)'
                log.warning(f'clip: ffmpeg failed ({r.returncode}): {r.stderr.strip()[-400:]}')
                return
            ts.unlink(missing_ok=True)
            self.clip_note = f'Saved clip: {mp4.name}'
            log.info(f'clip saved: {mp4} ({mp4.stat().st_size // 1024} KB from {n // 1024} KB recorded)')
        except Exception as e:
            self.clip_note = f'Clip failed: {e}'
            log.exception('clip failed')

    def open_clips(self):
        folder = Path(self.cfg.get('clips_dir') or (Path.home() / 'Videos' / 'Twitch Clips'))
        folder.mkdir(parents=True, exist_ok=True)
        os.startfile(folder)
        return {}

    def status(self):
        if self.current and not self.vlc_alive():   # user closed VLC: drop the stream too
            log.info(f'VLC was closed (exit code {self.vlc.returncode if self.vlc else "?"})')
            self.stop()
            self.message = 'VLC was closed'
        if self.current and self.sl and self.sl.poll() is not None and self.state == 'playing' and self.rec and self.rec.done:
            self.state, self.message = 'error', f'{self.current["name"]} ended or went offline'
            log.warning(f'streamlink for {self.current["login"]} stopped on its own (code {self.sl.returncode}) - stream ended or went offline')
        message = self.message
        if self.state == 'playing' and self.sl and time.time() < getattr(self.sl, 'ad_until', 0):
            message = self.sl.ad_note
        rewind = {}
        if self.rec and self.state == 'playing':
            lo, hi = self.rec.span()
            rewind = {'buffered': round(hi - lo)}
        return {'state': self.state, 'message': message, 'current': self.current,
                'pending': self.pending, 'clip': self.clip_note, 'log': list(self.log)[-6:], **rewind}


# ---------------------------------------------------------------- hop queue + surf + hotkeys

class Hopper:
    def __init__(self, cfg, player):
        self.cfg, self.player = cfg, player
        self.lock = threading.Lock()
        self.queue = []          # stream dicts in the order the page shows them
        self.history = []        # logins played, for "back"
        self.tried = None        # last stream asked for (may have failed)
        self.seen = set()
        self.surfing = False
        self.surf_next = 0.0
        threading.Thread(target=self._surf_loop, daemon=True).start()

    def set_queue(self, streams):
        with self.lock:
            self.queue = [s for s in streams if isinstance(s, dict) and s.get('login')]
        log.debug(f'hop list now {len(self.queue)} streams: ' + ', '.join(s['login'] for s in self.queue[:12])
                  + (' ...' if len(self.queue) > 12 else ''))

    def play(self, stream, remember=True):
        with self.lock:
            cur = self.player.current or self.player.pending
            if remember and cur and cur['login'] != stream['login']:
                self.history.append(cur)
                del self.history[:-50]
            self.seen.add(stream['login'])
            self.tried = stream
            self._arm_surf()
        self.player.play(stream)

    def _cur_index(self):
        # the last one tried counts, even if it failed (offline): Next then moves past it
        cur = self.player.pending or self.tried or self.player.current
        if not cur:
            return -1
        for i, s in enumerate(self.queue):
            if s['login'] == cur['login']:
                return i
        return -1

    def next(self):
        with self.lock:
            if not self.queue:
                log.info('next: the hop list is empty, nothing to hop to')
                return None
            i = self._cur_index()
            s = self.queue[(i + 1) % len(self.queue)]
        self.play(s)
        return s

    def random(self):
        with self.lock:
            unseen = [s for s in self.queue if s['login'] not in self.seen] or self.queue
            if not unseen:
                log.info('random: the hop list is empty, nothing to hop to')
                return None
            cur = self.player.current or {}
            pool = [s for s in unseen if s['login'] != cur.get('login')] or unseen
            s = random.choice(pool)
        self.play(s)
        return s

    def back(self):
        with self.lock:
            if not self.history:
                log.info('back: no earlier stream to go back to')
                return None
            s = self.history.pop()
        self.play(s, remember=False)
        return s

    def _arm_surf(self):
        self.surf_next = time.time() + max(5, int(self.cfg.get('surf_seconds') or 25))

    def set_surf(self, on):
        if bool(on) != self.surfing:
            log.info(f'surf {"on" if on else "off"} (every {self.cfg.get("surf_seconds")} s)')
        with self.lock:
            self.surfing = bool(on)
            self._arm_surf()
        if on and not (self.player.current or self.player.pending):
            self.next()

    def _surf_loop(self):
        while True:
            time.sleep(0.5)
            if not self.surfing:
                continue
            p = self.player
            if p.state == 'starting':
                self._arm_surf()     # count from when the picture is up, not from the click
                continue
            # an ad Streamlink is filtering shows no picture: don't count that time
            deadline = self.surf_next + (p.preroll if p.state == 'playing' else 0)
            if p.state == 'error' or time.time() >= deadline:
                log.debug('surf: ' + ('skipping a stream that failed' if p.state == 'error' else 'time is up, hopping'))
                self.next()

    def status(self):
        return {'surfing': self.surfing, 'surf_left': max(0, round(self.surf_next + self.player.preroll - time.time()))
                if self.surfing else 0, 'can_back': bool(self.history), 'seen': sorted(self.seen)}


HOTKEYS = {  # id: (modifiers, virtual key, action, label)
    1: (0x0003, 0x27, 'next', 'Ctrl+Alt+Right'),
    2: (0x0003, 0x25, 'back', 'Ctrl+Alt+Left'),
    3: (0x0003, 0x28, 'random', 'Ctrl+Alt+Down'),
    4: (0x0003, 0x26, 'surf', 'Ctrl+Alt+Up'),
    5: (0x0003, 0xBC, 'rewind', 'Ctrl+Alt+,'),       # back 10 s
    6: (0x0003, 0xBE, 'forward', 'Ctrl+Alt+.'),      # forward 10 s
    7: (0x0003, 0x23, 'live', 'Ctrl+Alt+End'),
    8: (0x0003, 0x43, 'clip', 'Ctrl+Alt+C'),         # clip the last minute (clip length setting)
}


def hotkey_thread(target):
    """Global hotkeys (work while VLC is fullscreen). Windows only.
    target: a Hopper, or a function giving the active window's Hopper."""
    if sys.platform != 'win32':
        return
    user32 = ctypes.windll.user32
    ok = []
    for hid, (mod, vk, _, label) in HOTKEYS.items():
        if user32.RegisterHotKey(None, hid, mod | 0x4000, vk):
            ok.append(label)
        else:
            log.warning(f'hotkey {label} is taken by another program')
    if ok:
        log.info('global hotkeys: ' + ', '.join(f'{HOTKEYS[i][3]} = {HOTKEYS[i][2]}' for i in HOTKEYS))
    import ctypes.wintypes as wt
    msg = wt.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        if msg.message == 0x0312:  # WM_HOTKEY
            action = HOTKEYS.get(msg.wParam, (0, 0, ''))[2]
            hopper = target() if callable(target) else target
            if hopper is None:
                continue
            try:
                if action == 'surf':
                    hopper.set_surf(not hopper.surfing)
                elif action in ('rewind', 'forward', 'live', 'clip'):
                    getattr(hopper.player, action)()
                else:
                    getattr(hopper, action)()
            except ValueError as e:
                log.info(f'hotkey {action}: {e}')
            except Exception as e:
                log.exception(f'hotkey {action} failed: {e}')



# ---------------------------------------------------------------- control bar docked to the VLC window

DEFAULT_BUTTONS = {'seek': [60, 30, 10], 'fwd': 10, 'clip': [30, 60, 120]}


def short(sec):
    sec = int(sec)
    if sec < 60:
        return f'{sec}s'
    if sec % 3600 == 0:
        return f'{sec // 3600}h'
    if sec % 60 == 0:
        return f'{sec // 60}m'
    return f'{sec // 60}m{sec % 60}s'


def clean_buttons(b):
    """Your rewind / forward / clip buttons (from the extension's popup), checked."""
    b = b if isinstance(b, dict) else {}

    def nums(v, lo, hi):
        out = []
        for x in v if isinstance(v, list) else []:
            if isinstance(x, (int, float)) and lo <= int(x) <= hi and int(x) not in out:
                out.append(int(x))
        return out[:6]
    seek = nums(b.get('seek'), 1, 4 * 3600) or DEFAULT_BUTTONS['seek']
    clip = nums(b.get('clip'), 5, 4 * 3600) or DEFAULT_BUTTONS['clip']
    fwd = b.get('fwd')
    fwd = int(fwd) if isinstance(fwd, (int, float)) and 1 <= int(fwd) <= 3600 else DEFAULT_BUTTONS['fwd']
    return {'seek': sorted(seek, reverse=True), 'fwd': fwd, 'clip': sorted(clip)}


class _UiThread:
    """All control bars share one Tk thread (Tkinter doesn't like several)."""

    def __init__(self):
        self.q = queue.Queue()
        self.lock = threading.Lock()
        self.thread = None
        self.root = self.tk = None

    def call(self, fn):
        with self.lock:
            if not self.thread:
                self.thread = threading.Thread(target=self._run, daemon=True, name='ui')
                self.thread.start()
        self.q.put(fn)

    def _run(self):
        try:
            import tkinter as tk
            self.tk, self.root = tk, tk.Tk()
        except Exception as e:
            log.warning(f'control bars not available (tkinter: {e!r})')
            return
        self.root.withdraw()
        self.root.after(20, self._pump)
        self.root.mainloop()

    def _pump(self):
        while True:
            try:
                fn = self.q.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception:
                log.exception('ui task failed')
        self.root.after(20, self._pump)


UI = _UiThread()


class DockBar:
    """A slim bar of Twitch controls stuck to the VLC window.

    It sits right under the VLC window (above it if there's no room below, inside its bottom edge
    if there's no room either way), moves and resizes with it, is hidden while VLC is minimised,
    and - being "owned" by VLC's window - stays in front of VLC but never in front of other apps.
    In full screen it hides, and slides in at the top of the screen when the mouse touches the top
    edge (VLC's own full-screen controls are at the bottom).
    """
    H = 34
    BG, BTN, BTN_HOVER, PRIMARY, PRIMARY_HOVER, FG, DIM, WARN = (
        '#18181b', '#2f2f35', '#3a3a3d', '#9147ff', '#772ce8', '#efeff1', '#adadb8', '#ffb300')

    def __init__(self, cfg, player, hopper, status_fn, windows=None, slot=1):
        self.cfg, self.player, self.hopper, self.status_fn = cfg, player, hopper, status_fn
        self.windows, self.slot = windows, slot   # several VLC windows: only the active one docks chat
        self.closed = False
        self.vlc_hwnd = self.bar_hwnd = None
        self.shown = False
        self.geom = None
        self.topmost = False
        self.owner = None
        self.buttons_key = None
        self.flash = ('', 0.0)
        self.status_text = ''
        if sys.platform == 'win32':
            UI.call(self._create)

    def is_active(self):
        return self.windows is None or self.windows.active == self.slot

    def close(self):
        """This VLC window is gone: remove its bar (and the chat it docked)."""
        self.closed = True

        def go():
            if self.chat_hwnd and self.player.vlc_window.ok and self.player.vlc_window.u32.IsWindow(self.chat_hwnd):
                self.player.vlc_window.u32.PostMessageW(self.chat_hwnd, 0x0010, 0, 0)
            if getattr(self, 'root', None):
                self.root.destroy()
        UI.call(go)

    # -- window
    def _create(self):
        tk = self.tk = UI.tk
        if tk is None or self.closed:
            return
        self.root = root = tk.Toplevel(UI.root)
        root.withdraw()
        root.overrideredirect(True)          # no title bar, no taskbar button
        root.configure(bg=self.BG)
        self.font = ('Segoe UI', 9)
        self.bar = tk.Frame(root, bg=self.BG)
        self.bar.pack(side='left', fill='y', padx=(6, 0))
        self.status = tk.Label(root, text='', bg=self.BG, fg=self.DIM, font=self.font, anchor='e', padx=10)
        self.status.pack(side='right', fill='both', expand=True)
        self._rebuild()
        root.after(40, self._tick)
        root.after(300, self._status_tick)
        log.debug(f'control bar {self.slot} ready')

    def _button(self, text, fn, tip='', primary=False):
        tk = self.tk
        bg, hover = (self.PRIMARY, self.PRIMARY_HOVER) if primary else (self.BTN, self.BTN_HOVER)
        b = tk.Label(self.bar, text=text, bg=bg, fg=self.FG, font=self.font, padx=8, pady=3, cursor='hand2')
        b.bind('<Enter>', lambda e: b.configure(bg=hover))
        b.bind('<Leave>', lambda e: b.configure(bg=bg))
        b.bind('<Button-1>', lambda e: self._do(fn, text))
        b.pack(side='left', padx=(0, 4), pady=5)
        return b

    def _gap(self):
        self.tk.Frame(self.bar, bg=self.BG, width=8).pack(side='left')

    def _rebuild(self):
        buttons = clean_buttons(self.cfg.get('buttons'))
        key = json.dumps(buttons)
        if key == self.buttons_key:
            return
        self.buttons_key = key
        for w in self.bar.winfo_children():
            w.destroy()
        p, h = self.player, self.hopper
        self._button('◀ Back', h.back)
        self._button('Next ▶', h.next, primary=True)
        self._gap()
        for s in buttons['seek']:
            self._button(f'⏪ {short(s)}', lambda s=s: p.rewind(s))
        self._button(f'{short(buttons["fwd"])} ⏩', lambda: p.forward(buttons['fwd']))
        self._button('Live', p.live)
        self._gap()
        for i, s in enumerate(buttons['clip']):
            self._button(('✂ Clip ' if i == 0 else '✂ ') + short(s), lambda s=s: p.clip(s))
        self._button('Clips', p.open_clips)
        self._gap()
        self._chat_menu()
        self.geom = None                     # width changed: place again

    CHAT_LABELS = {'off': 'Chat: off', 'left': 'Chat: left', 'right': 'Chat: right'}

    def _chat_menu(self):
        """Dropdown: Twitch chat next to VLC - off, on the left, or on the right."""
        tk = self.tk
        mb = tk.Menubutton(self.bar, text=self.CHAT_LABELS.get(self.cfg.get('dock_chat'), 'Chat: off') + ' ▾',
                           bg=self.BTN, fg=self.FG, activebackground=self.BTN_HOVER, activeforeground=self.FG,
                           font=self.font, padx=8, pady=3, relief='flat', bd=0, cursor='hand2')
        menu = tk.Menu(mb, tearoff=0, bg=self.BTN, fg=self.FG, activebackground=self.PRIMARY,
                       activeforeground=self.FG, font=self.font, bd=0)
        self.chat_choice = tk.StringVar(value=self.cfg.get('dock_chat') or 'off')
        for value, label in (('off', 'Off'), ('left', 'On the left'), ('right', 'On the right')):
            menu.add_radiobutton(label=label, value=value, variable=self.chat_choice,
                                 command=lambda v=value: self._set_chat(v))
        mb['menu'] = menu
        mb.pack(side='left', padx=(0, 4), pady=5)
        self.chat_button = mb

    def _set_chat(self, side):
        log.info(f'control bar: chat {side}')
        self.cfg.update(dock_chat=side)            # the extension opens/closes the chat window from the status

    def _do(self, fn, label):
        def run():
            try:
                fn()
            except ValueError as e:          # e.g. "nothing is playing"
                self.flash = (str(e), time.time() + 3)
            except Exception as e:
                log.exception(f'control bar: {label} failed')
                self.flash = (f'{label} failed: {e}', time.time() + 5)
        log.info(f'control bar: {label}')
        threading.Thread(target=run, daemon=True).start()

    # -- following the VLC window
    def _hide(self):
        if self.shown:
            self.root.withdraw()
            self.shown = False

    def _show(self, x, y, w, topmost, owner):
        geom = (int(x), int(y), int(w), self.H)
        if geom != self.geom:
            self.root.geometry('{2}x{3}+{0}+{1}'.format(*geom))
            self.geom = geom
        if not self.shown:
            self.root.deiconify()
            self.shown = True
            self.owner = None                # Windows may have recreated the frame
        if topmost != self.topmost:
            self.root.attributes('-topmost', topmost)
            self.topmost = topmost
        if owner != self.owner:
            self._set_owner(owner)

    def _set_owner(self, owner):
        u = self.player.vlc_window.u32
        self.root.update_idletasks()
        bar = u.GetAncestor(self.root.winfo_id(), 2)      # GA_ROOT: the bar's own top-level window
        if bar:
            u.SetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
            u.SetWindowLongPtrW.restype = ctypes.c_void_p
            u.SetWindowLongPtrW(bar, -8, owner or 0)       # GWL_HWNDPARENT = owner window
            self.owner = owner

    def _natural_width(self):
        self.root.update_idletasks()
        return self.bar.winfo_reqwidth() + 16 + min(self.status.winfo_reqwidth(), 260)

    def _tick(self):
        if self.closed:
            return
        try:
            if not self.bar_hwnd:                     # remembered here, on the UI thread, for other threads
                self.bar_hwnd = self.player.vlc_window.u32.GetAncestor(self.root.winfo_id(), 2) if self.player.vlc_window.ok else None
            self._rebuild()
            side = self.cfg.get('dock_chat') or 'off'
            if getattr(self, 'chat_button', None) and self.chat_choice.get() != side:
                self.chat_choice.set(side)
                self.chat_button.configure(text=self.CHAT_LABELS.get(side, 'Chat: off') + ' ▾')
            self._place()
            self._dock_chat()
        except Exception:
            log.debug('control bar: placing failed', exc_info=True)
        self.root.after(40, self._tick)

    # -- Twitch chat docked to VLC's left or right side
    chat_hwnd = None
    chat_set = None            # the rect we last put the chat window at
    chat_minimised = False     # we minimised it along with VLC
    chat_login = None          # the channel whose chat window we're docking

    def _dock_chat(self):
        side = self.cfg.get('dock_chat')
        p = self.player
        if not p.vlc_window.ok:
            return
        vw, u = p.vlc_window, p.vlc_window.u32
        if not p.vlc_alive():
            # VLC was closed: close the chat window with it (the extension does too; this is instant)
            if self.chat_hwnd and u.IsWindow(self.chat_hwnd):
                u.PostMessageW(self.chat_hwnd, 0x0010, 0, 0)       # WM_CLOSE
                log.info('chat: VLC was closed, closing the chat window')
            self.chat_hwnd = self.chat_set = None
            return
        if side not in ('left', 'right') or not self.is_active():
            return
        stream = p.pending or p.current
        login = stream and stream['login']
        if not (self.chat_hwnd and u.IsWindow(self.chat_hwnd) and self.chat_login == login):
            self.chat_hwnd, self.chat_set, self.chat_login = vw.find_chat(login), None, login
        chat = self.chat_hwnd
        vlc = self.vlc_hwnd if self.vlc_hwnd and u.IsWindow(self.vlc_hwnd) else vw.find(p.vlc.pid)
        if not chat or not vlc:
            return
        if vw.fullscreen_monitor(p.vlc.pid):
            return                                  # full screen: leave the chat where it is
        if u.IsIconic(vlc):                         # minimise with VLC...
            if not u.IsIconic(chat):
                u.ShowWindow(chat, 7)               # SW_SHOWMINNOACTIVE
                self.chat_minimised = True
            return
        if u.IsIconic(chat):
            if not self.chat_minimised:
                return                              # you minimised the chat yourself: leave it
            u.ShowWindow(chat, 4)                   # ...and come back with it (SW_SHOWNOACTIVATE)
            self.chat_minimised = False
        cur = vw.rect(chat)
        fg = u.GetForegroundWindow()
        # you dragged it wider/narrower: keep that width
        if self.chat_set and cur and fg == chat and abs(cur[2] - self.chat_set[2]) > 4:
            seen = vw.frame(chat)[2]
            if 200 <= seen <= 900:
                self.cfg.update(chat_width=seen)
                log.info(f'chat: width {seen} remembered')
        # line up the visible edges (Firefox's chat window and VLC both have invisible borders)
        r = vw.frame(vlc)
        work = vw.work_rect(vlc) or [r[0] - 10000, r[1], 20000 + r[2], r[3]]
        cw = max(200, min(900, int(self.cfg.get('chat_width') or 340)))
        h = r[3]
        if self.shown and not self.topmost and self.geom and self.geom[1] == r[1] + r[3]:
            h += self.H                             # reach down past the control bar too
        if side == 'left':
            x = max(work[0], r[0] - cw)
        else:
            right = max(r[0] + r[2], (self.geom[0] + self.geom[2]) if (self.shown and not self.topmost and self.geom) else 0)
            x = min(right, work[0] + work[2] - cw)
        want = vw.place_frame(chat, [x, r[1], cw, h])
        restack = fg in (vlc, self.bar_hwnd_now()) and fg != chat
        if want != cur or restack:
            # just behind VLC in the window order: above everything VLC is above, never over VLC itself
            flags = 0x0010 | (0 if restack else 0x0004)          # NOACTIVATE (| NOZORDER unless restacking)
            u.SetWindowPos(chat, vlc, want[0], want[1], want[2], want[3], flags)
            self.chat_set = want

    def bar_hwnd_now(self):
        try:
            return self.player.vlc_window.u32.GetAncestor(self.root.winfo_id(), 2)
        except Exception:
            return None

    def _place(self):
        p = self.player
        if self.cfg.get('dock_bar') is False or not p.vlc_alive() or not p.vlc_window.ok:
            self.vlc_hwnd = None
            return self._hide()
        vw, u = p.vlc_window, p.vlc_window.u32
        pid = p.vlc.pid
        if not (self.vlc_hwnd and u.IsWindow(self.vlc_hwnd)):
            self.vlc_hwnd = vw.find(pid)
        hwnd = self.vlc_hwnd
        if not hwnd:
            return self._hide()
        natural = self._natural_width()
        fs = vw.fullscreen_monitor(pid)
        if fs:                                # full screen: show at the top edge when the mouse goes there
            pt = vw.wt.POINT()
            u.GetCursorPos(ctypes.byref(pt))
            inside = fs[0] <= pt.x < fs[0] + fs[2]
            at_top = inside and fs[1] <= pt.y <= fs[1] + 3
            on_bar = self.shown and self.topmost and self.geom and inside and pt.y <= fs[1] + self.H + 40
            if at_top or on_bar:
                w = min(natural, fs[2] - 40)
                return self._show(fs[0] + (fs[2] - w) // 2, fs[1], w, True, None)
            return self._hide()
        if u.IsIconic(hwnd) or not u.IsWindowVisible(hwnd):
            return self._hide()
        r = vw.frame(hwnd)                    # VLC's visible edges (not its invisible resize border)
        work = vw.work_rect(hwnd) or [r[0], r[1] - 10000, r[2], 20000 + r[3]]
        # as wide as VLC; only wider when the buttons themselves don't fit (the status text just gets cut)
        w = max(r[2], min(self.bar.winfo_reqwidth() + 16, work[2]))
        x = min(max(r[0], work[0]), work[0] + work[2] - w) if w > r[2] else r[0]
        y = r[1] + r[3]                       # under the window
        if y + self.H > work[1] + work[3]:
            y = r[1] - self.H                 # no room: above it
            if y < work[1]:
                y = r[1] + r[3] - self.H - 6  # no room either: inside the bottom edge
        self._show(x, y, w, False, hwnd)

    # -- status text
    def _status_tick(self):
        if self.closed:
            return
        try:
            text, colour = self._status_text()
            if text != self.status_text:
                self.status.configure(text=text, fg=colour)
                self.status_text = text
        except Exception:
            log.debug('control bar: status failed', exc_info=True)
        self.root.after(500, self._status_tick)

    def _status_text(self):
        msg, until = self.flash
        if msg and time.time() < until:
            return msg, self.WARN
        st = self.status_fn()
        cur = st.get('pending') or st.get('current')
        if not cur:
            return 'Click ▶ VLC on a stream on twitch.tv', self.DIM
        if st.get('pending'):
            return f'Opening {cur["name"]}…', self.DIM
        if st.get('message'):
            return st['message'], self.WARN
        if st.get('clip') and not st['clip'].startswith('Saved clip'):
            return st['clip'], self.DIM
        fmt = lambda s: f'{s // 60}:{s % 60:02d}'
        behind = st.get('behind') or 0
        parts = [cur['name'], f'{fmt(behind)} behind live' if behind > 3 else 'live']
        if st.get('buffered'):
            parts.append(f'{fmt(st["buffered"])} recorded')
        if st.get('clip'):
            parts.append(st['clip'].replace('Saved clip: ', 'saved '))
        if self.windows and len(self.windows.items) > 1:
            parts.insert(0, f'[{self.slot}]' + (' active' if self.is_active() else ''))
        return ' · '.join(parts), self.DIM


# ---------------------------------------------------------------- talking to Chrome

class ChromeChannel:
    """Chrome native messaging: each message is a 4-byte length (native byte order) + UTF-8 JSON."""

    def __init__(self, inp, out):
        self.inp, self.out = inp, out
        self.lock = threading.Lock()

    def read(self):
        head = self.inp.read(4)
        if len(head) < 4:
            return None                       # The browser closed the connection
        n = struct.unpack('=I', head)[0]
        if n > 4 * 1024 * 1024:
            raise ValueError(f'message too big ({n} bytes)')
        return json.loads(self.inp.read(n).decode('utf-8'))

    def send(self, obj):
        data = json.dumps(obj).encode('utf-8')
        with self.lock:
            self.out.write(struct.pack('=I', len(data)) + data)
            self.out.flush()


def clean_stream(s):
    s = s if isinstance(s, dict) else {}
    login = str(s.get('login', '')).lower()
    if not re.match(r'^\w{1,25}$', login):
        return None
    viewers = s.get('viewers')
    # a display name is the login with other capitals, or non-Latin letters; anything else is
    # other text from Twitch's page (a title, or the name run together with something)
    name = str(s.get('name') or '').strip()
    if name.lower() != login and not (re.fullmatch(r'\S{1,25}', name) and re.search(r'[^\x00-\x7f]', name)):
        name = login
    title = str(s.get('title') or '').strip()
    if title.lower() == login:
        title = ''
    return {'login': login, 'name': name, 'title': title[:300],
            'game': str(s.get('game') or '')[:100], 'viewers': viewers if isinstance(viewers, int) else 0,
            'started': ''}


def status_of(player, hopper, cfg):
    st = {**player.status(), **hopper.status()}
    st.pop('seen', None)
    if st.get('state') == 'playing' and player.rec:
        try:
            _, hi = player.rec.span()
            st['behind'] = max(0, round(hi - player.watch_time()))
        except Exception:
            pass
    return {'type': 'status', 'vlc_open': player.vlc_alive(), 'queue_len': len(hopper.queue),
            'settings': {k: cfg.get(k) for k in ('quality', 'low_latency', 'surf_seconds', 'clip_seconds', 'seek_seconds', 'rewind_minutes', 'dock_bar', 'dock_chat')},
            **st}


def handle(msg, cfg, player, hopper):
    cmd = msg.get('cmd')
    if cmd == 'play':
        stream = clean_stream(msg.get('stream'))
        if not stream:
            raise ValueError('bad channel')
        queue = [q for q in (clean_stream(x) for x in (msg.get('queue') or [])[:200]) if q]
        if not any(q['login'] == stream['login'] for q in queue):
            queue.insert(0, stream)
        log.info(f'play {stream["login"]} from "{str(msg.get("from") or "twitch.tv")[:80]}" (list of {len(queue)})')
        hopper.set_queue(queue)
        hopper.play(stream)
        return {'queue': len(queue)}
    if cmd in ('next', 'back', 'random'):
        log.info(f'{cmd} (from the extension)')
        s = getattr(hopper, cmd)()
        return {'playing': s and s['login']}
    if cmd == 'surf':
        hopper.set_surf(bool(msg.get('on')))
        return {}
    if cmd == 'stop':
        hopper.set_surf(False)
        player.stop()
        return {}
    if cmd in ('rewind', 'forward'):
        secs = max(1, min(4 * 3600, int(msg.get('seconds') or player.cfg.get('seek_seconds') or 10)))
        return getattr(player, cmd)(secs)
    if cmd == 'live':
        return player.live()
    if cmd == 'clip':
        r = player.clip(msg.get('seconds'))
        log.info(f'clip: last {r["seconds"]} s -> {r["folder"]}')
        return r
    if cmd == 'open_clips':
        return player.open_clips()
    if cmd == 'settings':
        upd = {}
        if str(msg.get('clip_seconds', '')).isdigit():
            upd['clip_seconds'] = max(5, min(4 * 3600, int(msg['clip_seconds'])))
        if str(msg.get('seek_seconds', '')).isdigit():
            upd['seek_seconds'] = max(1, min(3600, int(msg['seek_seconds'])))
        if str(msg.get('rewind_minutes', '')).isdigit():
            upd['rewind_minutes'] = max(1, min(240, int(msg['rewind_minutes'])))
        if re.match(r'^[\w,]{1,40}$', str(msg.get('quality', ''))):
            upd['quality'] = msg['quality']
        if 'low_latency' in msg:
            upd['low_latency'] = bool(msg['low_latency'])
        if msg.get('dock_chat') in ('off', 'left', 'right'):
            upd['dock_chat'] = msg['dock_chat']
        if 'dock_bar' in msg:
            upd['dock_bar'] = bool(msg['dock_bar'])
        if 'buttons' in msg:
            upd['buttons'] = clean_buttons(msg['buttons'])
        if str(msg.get('surf_seconds', '')).isdigit():
            upd['surf_seconds'] = max(5, min(600, int(msg['surf_seconds'])))
        cfg.update(**upd)
        log.info(f'settings: {upd}')
        return {}
    if cmd == 'status':
        return {}
    raise ValueError(f'unknown command {cmd!r}')


class Windows:
    """Up to MAX VLC windows, each with its own stream, recording, hop list and control bar.
    The active one (the VLC window you clicked last) gets the popup's commands, the hotkeys,
    the docked chat - and, with audio_focus on, the sound."""
    MAX = 4

    class Slot:
        def __init__(self, n, cfg, windows):
            self.n = n
            self.player = Player(cfg, n)
            self.hopper = Hopper(cfg, self.player)
            self.bar = DockBar(cfg, self.player, self.hopper, lambda: status_of(self.player, self.hopper, cfg), windows, n)

    def __init__(self, cfg):
        self.cfg = cfg
        self.items = {}
        self.active = None
        self.lock = threading.RLock()
        threading.Thread(target=self._watch, daemon=True, name='windows').start()

    def active_slot(self):
        return self.items.get(self.active)

    def slot_for_play(self, new_window):
        with self.lock:
            cur = self.active_slot()
            if cur and not new_window:
                return cur
            if not new_window and self.items:
                return self.items[min(self.items)]
            free = [n for n in range(1, self.MAX + 1) if n not in self.items]
            if not free:
                raise ValueError(f'{self.MAX} VLC windows are open already - close one first')
            slot = self.Slot(free[0], self.cfg, self)
            ref = cur.player if cur else None
            # first time in this window: open just down-right of the active one, same size
            slot.player.vlc_window.fallback = (lambda ref=ref: self._cascade(ref))
            self.items[slot.n] = slot
            log.info(f'window {slot.n} opened ({len(self.items)} open)')
            return slot

    @staticmethod
    def _cascade(ref):
        if not ref or not ref.vlc_alive() or not ref.vlc_window.ok:
            return None
        h = ref.vlc_window.find(ref.vlc.pid)
        r = h and ref.vlc_window.normal_rect(h)
        return [r[0] + 40, r[1] + 40, r[2], r[3]] if r else None

    def set_active(self, n, why=''):
        with self.lock:
            if n not in self.items or n == self.active:
                return
            self.active = n
            log.info(f'window {n} is now active' + (f' ({why})' if why else ''))
            self._apply_audio()

    def _apply_audio(self):
        focus = self.cfg.get('audio_focus') is not False
        for n, slot in list(self.items.items()):
            threading.Thread(target=slot.player.set_muted, args=(focus and n != self.active,), daemon=True).start()

    def _watch(self):
        """Follow which VLC window you click, and forget windows that were closed."""
        u = ctypes.windll.user32 if sys.platform == 'win32' else None
        last_focus = None
        while True:
            time.sleep(0.2)
            try:
                with self.lock:
                    for n, slot in list(self.items.items()):
                        p = slot.player
                        if p.vlc is not None and not p.vlc_alive():
                            p.status()                 # notices VLC was closed and stops the stream
                            slot.bar.close()
                            del self.items[n]
                            log.info(f'window {n} closed ({len(self.items)} open)')
                            if self.active == n:
                                self.active = None
                                if self.items:
                                    self.set_active(min(self.items), 'the active window was closed')
                    focus = self.cfg.get('audio_focus') is not False
                    if focus != last_focus:
                        last_focus = focus
                        self._apply_audio()
                if not u:
                    continue
                fg = u.GetForegroundWindow()
                for n, slot in list(self.items.items()):
                    p = slot.player
                    if p.vlc_alive() and p.vlc_window.ok and fg and fg in (slot.bar.vlc_hwnd, slot.bar.bar_hwnd):
                        self.set_active(n, 'clicked')
            except Exception:
                log.debug('window watch failed', exc_info=True)

    def shutdown(self):
        for slot in list(self.items.values()):
            slot.player.shutdown()


def status_multi(windows, cfg):
    """The active window's status (what the popup and chat follow) + the list of open windows."""
    slot = windows.active_slot()
    if slot:
        st = status_of(slot.player, slot.hopper, cfg)
    else:
        st = {'type': 'status', 'vlc_open': False, 'queue_len': 0, 'state': 'idle', 'message': '',
              'current': None, 'pending': None, 'clip': '', 'surfing': False, 'surf_left': 0, 'can_back': False,
              'settings': {k: cfg.get(k) for k in ('quality', 'low_latency', 'surf_seconds', 'clip_seconds',
                                                   'seek_seconds', 'rewind_minutes', 'dock_bar', 'dock_chat')}}
    st['settings']['audio_focus'] = cfg.get('audio_focus') is not False
    st['windows'] = [{'n': n, 'active': n == windows.active, 'state': s.player.state,
                      'name': ((s.player.pending or s.player.current) or {}).get('name', '')}
                     for n, s in sorted(windows.items.items())]
    st['active_window'] = windows.active
    return st


def handle_multi(msg, cfg, windows):
    cmd = msg.get('cmd')
    if cmd == 'play':
        slot = windows.slot_for_play(bool(msg.get('new_window')))
        r = handle(msg, cfg, slot.player, slot.hopper)
        windows.set_active(slot.n, 'new stream')
        return {**r, 'window': slot.n}
    if cmd == 'activate':
        n = int(msg.get('window') or 0)
        if n not in windows.items:
            raise ValueError(f'no VLC window {n}')
        windows.set_active(n, 'chosen in the popup')
        return {}
    if cmd == 'settings':
        if 'audio_focus' in msg:
            cfg.update(audio_focus=bool(msg['audio_focus']))
        return handle(msg, cfg, None, None)
    if cmd == 'status':
        return {}
    if cmd not in ('next', 'back', 'random', 'surf', 'stop', 'rewind', 'forward', 'live', 'clip', 'open_clips'):
        raise ValueError(f'unknown command {cmd!r}')
    slot = windows.active_slot()
    if not slot:
        raise ValueError('nothing is playing')
    return handle(msg, cfg, slot.player, slot.hopper)


def main():
    setup_logging(LOG_PATH, console=False)
    chan = ChromeChannel(sys.stdin.buffer, sys.stdout.buffer)
    sys.stdout = sys.stderr                    # a stray print must never corrupt the channel to Chrome
    log.info('=' * 20 + f' VLC helper started by the browser (python {sys.version.split()[0]}) ' + '=' * 20)
    cfg = Config(CONFIG_PATH)
    log.debug(f'vlc: {find_vlc(cfg)} | streamlink: {find_streamlink(cfg)}')
    windows = Windows(cfg)
    threading.Thread(target=hotkey_thread, args=(lambda: (windows.active_slot() or None) and windows.active_slot().hopper,),
                     daemon=True, name='hotkeys').start()

    def push_status():
        last = None
        while True:
            try:
                st = status_multi(windows, cfg)
                if st != last:
                    chan.send(st)
                    last = st
            except (OSError, ValueError):
                return                         # Chrome went away
            except Exception:
                log.exception('status update failed')
            time.sleep(0.5)
    threading.Thread(target=push_status, daemon=True, name='status').start()

    try:
        while True:
            msg = chan.read()
            if msg is None:
                break
            reply = {'type': 'reply', 'id': msg.get('id'), 'ok': True}
            try:
                reply.update(handle_multi(msg, cfg, windows) or {})
            except Exception as e:
                log.warning(f'command {msg.get("cmd")!r} failed: {e}', exc_info=not isinstance(e, ValueError))
                reply.update(ok=False, error=str(e))
            chan.send(reply)
    except Exception:
        log.exception('connection to Chrome failed')
    finally:
        log.info('The browser closed the connection - stopping Streamlink and exiting (VLC stays open)')
        windows.shutdown()


if __name__ == '__main__':
    main()
