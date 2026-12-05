"""Batch-analyse a streaming (Spotify, TIDAL...) playlist in rekordbox on Windows.

rekordbox only analyses a streaming track (BPM, key, beatgrid, waveform) once it is
loaded onto a deck. This walks down a playlist and loads each track for you:
load to a deck, move to the next row, wait, repeat, rotating through the decks.

Same idea as the macOS AppleScript at
https://github.com/adamsmithkipnis/rekordbox-batch-analyze, written for Windows.

Load keys:
  By default this presses rekordbox's own default shortcuts, Shift+Left (load to
  deck 1) and Shift+Right (load to deck 2), so nothing needs setting up.
  If you changed those, or want 3-4 decks, assign Ctrl+1 / Ctrl+2 / Ctrl+3 / Ctrl+4 to
  "Load to Deck 1-4" in rekordbox > Preferences > Keyboard and use --load-keys ctrl-numbers.
  Turn STEMS off on the decks either way.

Two ways to run:
  With a playlist (--playlist NAME, a playlist in rekordbox's own tree):
     Open the playlist and sort it by KEY so the tracks with no key (not analysed yet)
     are at the top, then click the top track. Before each load the selection is put
     back at the top and moved down onto the first track that hasn't been loaded yet
     (worked out from rekordbox's library), so it doesn't matter that an analysed track
     jumps to the bottom. Nothing waits for analysis. It stops when none are left.
  Without (any list, e.g. straight from the Spotify tree):
     every row from the selected one down is loaded, on a fixed timer.
     Sort by # (or Title/Artist - not BPM or Key) and click the first track to load.
  Either way: rekordbox in PERFORMANCE mode, signed in to the streaming service.
  Start, then leave the mouse and keyboard alone. Switching window stops it.

Standalone:  python analyze.py --playlist Practice
             python analyze.py --list-playlists
"""
import argparse
import ctypes
import os
import sys
import tempfile
import time
from dataclasses import dataclass

WINDOWS = sys.platform == "win32"
if getattr(sys, "frozen", False):
    LOG_PATH = os.path.join(tempfile.gettempdir(), "brandons-rekordbox-utils-analyze.log")
else:
    LOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "analyze.log")


@dataclass
class Settings:
    total_tracks: int = 500             # how many tracks to load in one run
    seconds_per_track: float = 2        # shortest wait between loads (without a playlist this
                                        # is the only pacing, so allow time for a track to analyse)
    batch_size: int = 40                # tracks before a longer pause
    batch_pause_seconds: float = 300    # length of that pause
    limit_cooldown_seconds: float = 120 # wait after rekordbox pops up a message (streaming limit)
    decks: int = 2                      # rotate through this many decks
    load_keys: str = "shift-arrows"     # "shift-arrows" (rekordbox default) or "ctrl-numbers"
    playlist_id: str = ""               # a rekordbox playlist: skip what's analysed (see rbdb.py)
    track_timeout: float = 20           # with a playlist: longest wait after a pass before rechecking
    start_delay: float = 5              # seconds before the first load


class Stop(Exception):
    pass


# ------------------------------------------------------------ Windows plumbing
VK_SHIFT, VK_CONTROL, VK_RETURN = 0x10, 0x11, 0x0D
VK_LEFT, VK_UP, VK_RIGHT, VK_DOWN = 0x25, 0x26, 0x27, 0x28
LOAD_KEYS = {                           # (modifier, key) that loads the selected track to deck 1, 2...
    "shift-arrows": [(VK_SHIFT, VK_LEFT), (VK_SHIFT, VK_RIGHT)],
    "ctrl-numbers": [(VK_CONTROL, key) for key in (0x31, 0x32, 0x33, 0x34)],
}
EXTENDED_KEYS = {VK_LEFT, VK_UP, VK_RIGHT, VK_DOWN}
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP = 0x0001, 0x0002

if WINDOWS:
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_void_p)]

    class MOUSEINPUT(ctypes.Structure):     # only here so INPUT has the right size
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                    ("dwExtraInfo", ctypes.c_void_p)]

    class _INPUTUNION(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]

    class INPUT(ctypes.Structure):
        _anonymous_ = ("u",)
        _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]

    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
    user32.MapVirtualKeyW.restype = wintypes.UINT
    user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
    user32.SendInput.restype = wintypes.UINT
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                                    wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]


def _key(vk, up=False):
    """One key event, sent as hardware-style input so rekordbox sees a real key press."""
    flags = (KEYEVENTF_KEYUP if up else 0) | (KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_KEYS else 0)
    event = INPUT()
    event.type = 1                                           # INPUT_KEYBOARD
    event.ki = KEYBDINPUT(wVk=vk, wScan=user32.MapVirtualKeyW(vk, 0), dwFlags=flags)
    user32.SendInput(1, ctypes.byref(event), ctypes.sizeof(INPUT))


def tap(vk, modifier=None):
    if modifier:
        _key(modifier)
        time.sleep(0.06)
    _key(vk)
    time.sleep(0.06)
    _key(vk, up=True)
    if modifier:
        time.sleep(0.06)
        _key(modifier, up=True)


def _pid(hwnd):
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def _process_name(pid):
    handle = kernel32.OpenProcess(0x1000, False, pid)       # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(1024)
        buffer = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return os.path.basename(buffer.value).lower()
        return ""
    finally:
        kernel32.CloseHandle(handle)


def find_rekordbox():
    """The main rekordbox window (largest visible window of rekordbox.exe), or None."""
    found = []

    def visit(hwnd, _):
        if user32.IsWindowVisible(hwnd) and user32.GetWindowTextLengthW(hwnd):
            if _process_name(_pid(hwnd)) == "rekordbox.exe":
                rect = wintypes.RECT()
                user32.GetWindowRect(hwnd, ctypes.byref(rect))
                found.append(((rect.right - rect.left) * (rect.bottom - rect.top), hwnd))
        return True

    user32.EnumWindows(WNDENUMPROC(visit), 0)
    return max(found)[1] if found else None


def front(main):
    """What is in front: 'main' (rekordbox), 'popup' (a rekordbox message) or 'away'."""
    hwnd = user32.GetForegroundWindow()
    if hwnd == main:
        return "main"
    if hwnd and _pid(hwnd) == _pid(main):
        return "popup"
    return "away"


# -------------------------------------------------------------------- the run
def run(settings=None, log=print, should_stop=lambda: False):
    """Load tracks until done or stopped. Returns a sentence saying why it ended."""
    s = settings or Settings()
    if not WINDOWS:
        raise RuntimeError("this only works on windows.")
    if s.load_keys not in LOAD_KEYS:
        raise RuntimeError(f"load keys must be one of: {', '.join(LOAD_KEYS)}.")
    keys = LOAD_KEYS[s.load_keys]
    if not 1 <= s.decks <= len(keys):
        raise RuntimeError(f"with those load keys, decks must be between 1 and {len(keys)}.")
    main = find_rekordbox()
    if not main:
        raise RuntimeError("rekordbox isn't open.")

    def wait(seconds, note=None):
        end = time.monotonic() + seconds
        while True:
            left = end - time.monotonic()
            if should_stop():
                raise Stop("stopped.")
            if front(main) == "away":
                raise Stop("stopped: rekordbox is no longer the window in front.")
            if left <= 0:
                return
            if note:
                log(note.format(int(left) + 1))
            time.sleep(min(0.25, left))

    def clear_popup():
        """A rekordbox message (usually the streaming limit) is up: wait, then dismiss it."""
        log("rekordbox showed a message. cooling down…")
        end = time.monotonic() + s.limit_cooldown_seconds
        while time.monotonic() < end:
            if should_stop():
                raise Stop("stopped.")
            if front(main) == "away":
                raise Stop("stopped: rekordbox is no longer the window in front.")
            log(f"rekordbox showed a message. retrying in {int(end - time.monotonic()) + 1}s")
            time.sleep(0.25)
        if front(main) == "popup":
            tap(VK_RETURN)
            time.sleep(1.0)
        if front(main) == "popup":
            raise Stop("stopped: rekordbox has a message open that needs you.")

    if user32.IsIconic(main):
        user32.ShowWindow(main, 9)                           # restore from minimised
    user32.SetForegroundWindow(main)
    time.sleep(0.6)
    if front(main) == "away":
        raise RuntimeError("couldn't bring rekordbox to the front. click its window, then start again.")

    state = {"loaded": 0, "done": 0, "total": 0}

    def note_log(text):
        """Keep a record of what was pressed, for working out what happened afterwards."""
        try:
            with open(LOG_PATH, "a", encoding="utf-8") as fh:
                fh.write(time.strftime("%Y-%m-%d %H:%M:%S ") + text + "\n")
        except OSError:
            pass

    def blind():
        """No library to consult: load every row from the selected one downwards."""
        deck = 0
        while state["loaded"] < s.total_tracks:
            if front(main) == "popup":                       # appeared during the last wait:
                clear_popup()                                # that track probably didn't load,
                if state["loaded"]:                          # so step back and load it again
                    tap(VK_UP)
                    time.sleep(0.4)
                    state["loaded"] -= 1
                    deck = (deck - 1) % s.decks
            modifier, key = keys[deck]
            tap(key, modifier)                               # load the selected track
            time.sleep(0.5)
            if front(main) == "popup":                       # refused straight away: retry it
                clear_popup()
                continue
            tap(VK_DOWN)                                     # move to the next row
            state["loaded"] += 1
            deck = (deck + 1) % s.decks
            loaded = state["loaded"]
            if loaded >= s.total_tracks:
                break
            if s.batch_size and loaded % s.batch_size == 0:
                wait(s.batch_pause_seconds, f"loaded {loaded} of {s.total_tracks}. batch pause, {{}}s left")
            else:
                wait(s.seconds_per_track, f"loaded {loaded} of {s.total_tracks}. next in {{}}s")
        return f"done. loaded {state['loaded']} tracks."

    def smart():
        """Playlist sorted by Key: tracks that aren't analysed (no key yet) sit at the top, and
        a track jumps to the bottom, taking the selection with it, the moment it is analysed.

        So the selection is never trusted. Before every load it is put back at the top, then
        moved down past the tracks that are loaded and still analysing, onto the first one
        that hasn't been loaded. How many that is comes from rekordbox's library:
        (loads so far) minus (tracks that have finished since the pass began). Nothing waits
        for analysis. A lost key press costs one track, which the next pass picks up.
        """
        import rbdb

        def count():
            rows = rbdb.playlist_tracks(s.playlist_id)
            return len(rows), sum(not row["analysed"] for row in rows)

        def press(key, times, gap=0.1):
            for n in range(times):
                if n % 10 == 0:
                    wait(0)                                  # still allowed to carry on?
                tap(key)
                time.sleep(gap)

        size, start = count()
        left = start
        total = state["total"] = start
        if not start:
            return "nothing to do: every track in that playlist is already analysed."
        note_log(f"start: {start} of {size} tracks to analyse")
        attempt = stalls = deck = 0
        while left > 0:
            attempt += 1
            press(VK_UP, size + 5 if attempt > 1 else 5)     # all the way to the top
            base, loads, near = left, 0, 0                   # near: how far from the top we may be
            rows = min(base, s.total_tracks)
            progress_at = time.monotonic()
            while loads < rows:
                if front(main) == "popup":
                    clear_popup()
                now_left = count()[1]
                if now_left < left:
                    left, progress_at = now_left, time.monotonic()
                state["done"] = max(start - left, 0)
                if left == 0:
                    break
                if loads >= 4 and time.monotonic() - progress_at > 30:
                    note_log(f"pass {attempt}: nothing analysed for 30s, starting again from the top")
                    break                                    # lost our place: re-anchor
                target = max(loads - (base - left), 0)       # loaded tracks still sitting above
                press(VK_UP, near + 4)                       # back to the top row
                press(VK_DOWN, target, 0.12)                 # down onto the first unloaded track
                modifier, key = keys[deck]
                tap(key, modifier)                           # load it
                deck = (deck + 1) % s.decks
                loads += 1
                state["loaded"] += 1
                time.sleep(0.4)
                if front(main) == "popup":
                    clear_popup()
                tap(VK_DOWN)                                 # step off it so it can't carry the
                near = target + 1                            # selection to the bottom when it finishes
                note = f"pass {attempt}: loaded {loads} of {rows}. analysed {state['done']} of {total}."
                if s.batch_size and state["loaded"] % s.batch_size == 0 and loads < rows:
                    wait(s.batch_pause_seconds, note + " batch pause, {}s left")
                else:
                    wait(max(s.seconds_per_track, 0.3), note)
            # give the last loads a moment, for as long as the count is still dropping
            end = last_drop = time.monotonic()
            end += s.track_timeout
            while left > 0 and time.monotonic() < end and time.monotonic() - last_drop < 8:
                state["done"] = max(start - left, 0)
                wait(1.0, f"pass {attempt} done. analysed {state['done']} of {total}, checking…")
                now_left = count()[1]
                if now_left < left:
                    left, last_drop = now_left, time.monotonic()
            state["done"] = max(start - left, 0)
            note_log(f"pass {attempt}: {loads} loads; {base - left} got analysed; {left} left")
            stalls = 0 if left < base else stalls + 1
            if stalls >= 2:
                break
        if left:
            return f"done. analysed {state['done']} of {total}. {left} still not analysed."
        return f"done. analysed {state['done']} of {total}."

    try:
        wait(s.start_delay, "starting in {}s. hands off the mouse and keyboard")
        return smart() if s.playlist_id else blind()
    except Stop as stop:
        if s.playlist_id:
            return f"{stop} analysed {state['done']} of {state['total']}."
        return f"{stop} loaded {state['loaded']} track{'s' if state['loaded'] != 1 else ''}."


if __name__ == "__main__":
    defaults = Settings()
    parser = argparse.ArgumentParser(description="Load a rekordbox streaming playlist onto the decks so it gets analysed.")
    parser.add_argument("--total-tracks", type=int, default=defaults.total_tracks)
    parser.add_argument("--seconds-per-track", type=float, default=defaults.seconds_per_track)
    parser.add_argument("--batch-size", type=int, default=defaults.batch_size)
    parser.add_argument("--batch-pause-seconds", type=float, default=defaults.batch_pause_seconds)
    parser.add_argument("--limit-cooldown-seconds", type=float, default=defaults.limit_cooldown_seconds)
    parser.add_argument("--decks", type=int, default=defaults.decks)
    parser.add_argument("--load-keys", choices=list(LOAD_KEYS), default=defaults.load_keys)
    parser.add_argument("--start-delay", type=float, default=defaults.start_delay)
    parser.add_argument("--track-timeout", type=float, default=defaults.track_timeout)
    parser.add_argument("--playlist", default="", help="name of a rekordbox playlist (skips analysed tracks)")
    parser.add_argument("--list-playlists", action="store_true")
    args = parser.parse_args()
    options = vars(args)
    name, listing = options.pop("playlist"), options.pop("list_playlists")
    if name or listing:
        import rbdb
        found = rbdb.playlists()
        if listing:
            for p in found:
                print(f'{p["name"]}: {p["left"]} of {p["total"]} not analysed yet')
            sys.exit()
        match = [p for p in found if p["name"].lower() == name.lower()]
        if not match:
            sys.exit(f"no playlist called {name!r}. try --list-playlists")
        options["playlist_id"] = match[0]["id"]
    last = [None]

    def show(message):
        if message != last[0]:
            last[0] = message
            print("\r" + message.ljust(78), end="", flush=True)

    try:
        print("\n" + run(Settings(**options), log=show))
    except (RuntimeError, KeyboardInterrupt) as error:
        print(f"\n{error or 'stopped.'}")
