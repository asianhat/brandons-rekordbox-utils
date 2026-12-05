"""A small Soulseek client: sign in, search, download one file. Standard library only.

The search and pick rules come from bdavs3/spotifyseek (minus its Spotify half): the query
is tidied up, only shares with a free upload slot are kept, the preferred file type goes
first and the fastest sharer wins.

    client = Client()
    client.login("name", "password")
    client.search("artist title", on_results)      # on_results(list of dicts), from other threads
    path = client.download(item, folder)
"""
import base64
import csv
import hashlib
import itertools
import json
import os
import queue
import random
import re
import socket
import struct
import sys
import threading
import time
import zlib
from pathlib import Path

SERVER = ("server.slsknet.org", 2242)
LISTEN_PORTS = range(2234, 2240)       # the first free one is where other users reach us
AUDIO = ("mp3", "flac", "m4a", "aiff", "wav")
START_WAIT = 90                        # seconds to wait for a sharer to start sending
STALL = 60                             # seconds with no data before a transfer is given up
MAX_MESSAGE = 32 * 1024 * 1024
CONFIG = Path(os.environ.get("APPDATA") or Path.home()) / "brandons-rekordbox-utils" / "soulseek.json"


class SlskError(Exception):
    pass


class Cancelled(SlskError):
    pass


class _Idle(Exception):
    """Nothing arrived on a connection for a while."""


# ----------------------------------------------------------------- messages
def _s(data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    return struct.pack("<I", len(data)) + data


def _text(raw):
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


class _Msg:
    def __init__(self, data):
        self.d, self.i = data, 0

    def _take(self, n):
        chunk = self.d[self.i:self.i + n]
        if len(chunk) < n:
            raise struct.error("message too short")
        self.i += n
        return chunk

    def u8(self):
        return self._take(1)[0]

    def u32(self):
        return struct.unpack("<I", self._take(4))[0]

    def u64(self):
        return struct.unpack("<Q", self._take(8))[0]

    def raw(self):
        return bytes(self._take(self.u32()))

    def text(self):
        return _text(self.raw())

    def ip(self):
        return ".".join(str(b) for b in reversed(self._take(4)))

    def left(self):
        return len(self.d) - self.i


def _recv(sock, n, idle_ok=False):
    data = b""
    while len(data) < n:
        try:
            chunk = sock.recv(n - len(data))
        except socket.timeout:
            if idle_ok and not data:
                raise _Idle()
            raise
        if not chunk:
            raise ConnectionError("connection closed")
        data += chunk
    return data


def _read(sock, limit=MAX_MESSAGE, idle_ok=False):
    (size,) = struct.unpack("<I", _recv(sock, 4, idle_ok))
    if size > limit:
        raise ConnectionError("message too large")
    return _recv(sock, size)


def _send_peer(sock, code, payload=b""):
    sock.sendall(struct.pack("<II", len(payload) + 4, code) + payload)


# ------------------------------------------------------------------ helpers
def clean_query(text):
    """spotifyseek's tidy-up: 'Song - Extended Mix' -> 'Song Extended Mix', and so on."""
    for old, new in (("...", ""), ("- ", ""), ("/", " "), ("-", " "), (".", " "), ("'", ""),
                     ("!", ""), ("Original Mix", "")):
        text = text.replace(old, new)
    return " ".join(text.split())


def rank(items, prefer=""):
    """Audio files with a free slot; the preferred type first, then the fastest sharer."""
    keep = [f for f in items if f["slots"] and f["ext"] in AUDIO]
    return sorted(keep, key=lambda f: (f["ext"] != prefer, -f["speed"], f["name"].lower()))


def safe_name(text):
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", text).strip(" .") or "track"


def _free_path(path):
    n, out = 2, path
    while out.exists():
        out = path.with_name(f"{path.stem} ({n}){path.suffix}")
        n += 1
    return out


class _Download:
    def __init__(self, user, raw, part):
        self.user, self.raw, self.part = user, raw, part
        self.token = None
        self.size = self.got = 0
        self.place = None                 # position in the sharer's queue, if they said
        self.receiving = False
        self.stop = False
        self.error = None
        self.sock = None
        self.finished = threading.Event()

    def fail(self, reason):
        self.error = self.error or reason
        self.finished.set()


# ------------------------------------------------------------------- client
class Client:
    def __init__(self):
        self.user = None
        self.reason = ""                  # why the last session ended
        self.on_drop = None               # called (from another thread) when the session ends
        self._sock = None
        self._listener = None
        self._send_lock = threading.Lock()
        self._lock = threading.Lock()
        self._tokens = itertools.count(random.randrange(1, 1 << 20))
        self._searches = {}               # token -> callback
        self._addresses = {}              # user -> queues waiting for (ip, port)
        self._pierce = {}                 # token -> queue waiting for the user to connect to us
        self._downloads = []

    @property
    def connected(self):
        return self._sock is not None

    # ---- session
    def login(self, user, password):
        user, password = user.strip(), password
        if not user or not password:
            raise SlskError("enter your soulseek username and password first.")
        self.close()
        try:
            sock = socket.create_connection(SERVER, timeout=15)
        except OSError as exc:
            raise SlskError("couldn't reach the soulseek server. check your connection "
                            "and try again.") from exc
        try:
            digest = hashlib.md5((user + password).encode("utf-8")).hexdigest()
            body = _s(user) + _s(password) + struct.pack("<I", 160) + _s(digest) + struct.pack("<I", 1)
            sock.sendall(struct.pack("<II", len(body) + 4, 1) + body)
            while True:
                msg = _Msg(_read(sock))
                if msg.u32() == 1:
                    break
            if not msg.u8():
                reason = msg.text() if msg.left() else ""
                raise SlskError({"INVALIDPASS": "soulseek says that password is wrong.",
                                 "INVALIDUSERNAME": "soulseek says that username isn't valid."
                                 }.get(reason, f"soulseek refused the sign-in. {reason}".strip()))
        except (OSError, struct.error) as exc:
            sock.close()
            raise SlskError("the soulseek server hung up during sign-in. try again.") from exc
        except SlskError:
            sock.close()
            raise
        sock.settimeout(None)
        self._sock, self.user, self.reason = sock, user, ""
        self._listener = self._listen()
        self._server(2, struct.pack("<I", self._listener.getsockname()[1]))   # where to reach us
        self._server(28, struct.pack("<I", 2))                                # status: online
        self._server(35, struct.pack("<II", 0, 0))                            # sharing nothing
        for target, arg in ((self._server_loop, sock), (self._accept_loop, self._listener),
                            (self._ping_loop, sock)):
            threading.Thread(target=target, args=(arg,), daemon=True).start()

    @staticmethod
    def _listen():
        for port in list(LISTEN_PORTS) + [0]:
            listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                listener.bind(("", port))
                listener.listen(50)
                return listener
            except OSError:
                listener.close()
        raise SlskError("couldn't open a port for soulseek to use.")

    def close(self):
        with self._lock:
            sock, self._sock = self._sock, None
            listener, self._listener = self._listener, None
            downloads = list(self._downloads)
        self._searches = {}
        for dl in downloads:
            dl.fail("signed out.")
        for s in (sock, listener):
            if s is not None:
                try:
                    s.close()
                except OSError:
                    pass

    def _server(self, code, payload=b""):
        sock = self._sock
        if sock is None:
            raise SlskError(self.reason or "not signed in to soulseek.")
        try:
            with self._send_lock:
                sock.sendall(struct.pack("<II", len(payload) + 4, code) + payload)
        except OSError as exc:
            raise SlskError("the connection to soulseek dropped. sign in again.") from exc

    def _server_loop(self, sock):
        reason = "the connection to soulseek dropped. sign in again."
        try:
            while True:
                msg = _Msg(_read(sock))
                code = msg.u32()
                if code == 3:                                  # a user's address
                    user, ip, port = msg.text(), msg.ip(), msg.u32()
                    with self._lock:
                        asked = self._addresses.pop(user, [])
                    for waiting in asked:
                        waiting.put((ip, port))
                elif code == 18:                               # a user asks us to connect to them
                    user, kind, ip, port, token = msg.text(), msg.text(), msg.ip(), msg.u32(), msg.u32()
                    threading.Thread(target=self._answer, args=(user, kind, ip, port, token),
                                     daemon=True).start()
                elif code == 41:                               # signed in from somewhere else
                    reason = ("soulseek signed this app out because the account signed in "
                              "somewhere else (is SoulseekQt or Nicotine+ running?).")
                    break
        except (OSError, struct.error):
            pass
        if self._sock is sock:
            self.close()
            self.reason = reason
            if self.on_drop:
                self.on_drop(reason)

    def _ping_loop(self, sock):
        ticks = 0
        while self._sock is sock:
            time.sleep(1)
            ticks += 1
            if ticks % 120 == 0:
                try:
                    self._server(32)
                except SlskError:
                    return

    # ---- connections with other users
    def _accept_loop(self, listener):
        while True:
            try:
                conn, _addr = listener.accept()
            except OSError:
                return
            threading.Thread(target=self._inbound, args=(conn,), daemon=True).start()

    def _inbound(self, conn):
        try:
            conn.settimeout(20)
            msg = _Msg(_read(conn, 4096))
            code = msg.u8()
            if code == 0:                                      # the reply to our own request
                waiting = self._pierce.pop(msg.u32(), None)
                if waiting:
                    waiting.put(conn)
                    return
            elif code == 1:
                user, kind = msg.text(), msg.text()
                self._serve(conn, user, kind)
                return
        except (OSError, struct.error):
            pass
        conn.close()

    def _answer(self, user, kind, ip, port, token):
        try:
            sock = socket.create_connection((ip, port), timeout=10)
        except OSError:
            return
        try:
            sock.sendall(struct.pack("<IBI", 5, 0, token))
        except OSError:
            sock.close()
            return
        self._serve(sock, user, kind)

    def _serve(self, sock, user, kind):
        try:
            if kind == "P":
                self._peer_loop(sock, user)
            elif kind == "F":
                self._receive(sock, user)
        except (OSError, struct.error, zlib.error):
            pass
        finally:
            try:
                sock.close()
            except OSError:
                pass

    def _peer_loop(self, sock, user):
        sock.settimeout(30)
        while self.connected:
            try:
                msg = _Msg(_read(sock, idle_ok=True))
            except _Idle:
                if any(dl.user == user for dl in self._downloads):
                    continue                                   # waiting in their queue
                return
            code = msg.u32()
            if code == 9:
                self._results(msg.d[msg.i:])
            elif code == 40:                                   # "ready to send you this file"
                direction, token, raw = msg.u32(), msg.u32(), msg.raw()
                if direction != 1:
                    continue
                dl = self._find(user, raw)
                if dl and not dl.receiving:
                    dl.token = token
                    dl.size = msg.u64() if msg.left() >= 8 else 0
                    _send_peer(sock, 41, struct.pack("<IB", token, 1))
                else:
                    _send_peer(sock, 41, struct.pack("<IB", token, 0) + _s("Cancelled"))
            elif code == 44:                                   # place in queue
                dl = self._find(user, msg.raw())
                if dl:
                    dl.place = msg.u32()
            elif code == 46:                                   # upload failed
                dl = self._find(user, msg.raw())
                if dl and not dl.receiving:
                    dl.fail("that user's upload failed. try another result.")
            elif code == 50:                                   # upload denied
                dl = self._find(user, msg.raw())
                if dl:
                    why = msg.text() if msg.left() else ""
                    dl.fail(f"that user refused the download ({why or 'no reason given'}). "
                            "try another result.")

    def _find(self, user, raw):
        return next((dl for dl in self._downloads if dl.user == user and dl.raw == raw), None)

    def _results(self, data):
        msg = _Msg(zlib.decompress(data))
        user, token = msg.text(), msg.u32()
        callback = self._searches.get(token)
        if not callback:
            return
        files = []
        for _ in range(msg.u32()):
            msg.u8()
            raw, size = msg.raw(), msg.u64()
            msg.raw()
            attrs = {}
            for _ in range(msg.u32()):
                key = msg.u32()
                attrs[key] = msg.u32()
            path = _text(raw)
            name = path.replace("/", "\\").rsplit("\\", 1)[-1]
            files.append({"user": user, "raw": raw, "path": path, "name": name, "size": size,
                          "ext": name.rsplit(".", 1)[-1].lower() if "." in name else "",
                          "bitrate": attrs.get(0, 0), "seconds": attrs.get(1, 0)})
        slots = bool(msg.u8()) if msg.left() >= 1 else True
        speed = msg.u32() if msg.left() >= 4 else 0
        waiting = msg.u32() if msg.left() >= 4 else 0
        for f in files:
            f.update(slots=slots, speed=speed, queue=waiting)
        if files:
            callback(files)

    def _peer(self, user):
        """A fresh connection to `user`: straight to them, or (if they can't be reached)
        by asking them through the server to connect to us."""
        waiting = queue.Queue()
        with self._lock:                  # several downloads may be asking about the same user
            self._addresses.setdefault(user, []).append(waiting)
        self._server(3, _s(user))
        try:
            ip, port = waiting.get(timeout=10)
        except queue.Empty:
            raise SlskError("soulseek didn't say where that user is. try another result.") from None
        finally:
            with self._lock:
                if waiting in self._addresses.get(user, []):
                    self._addresses[user].remove(waiting)
        if ip == "0.0.0.0":
            raise SlskError("that user has gone offline. try another result.")
        if port:
            try:
                sock = socket.create_connection((ip, port), timeout=10)
                init = b"\x01" + _s(self.user) + _s("P") + struct.pack("<I", 0)
                sock.sendall(struct.pack("<I", len(init)) + init)
                return sock
            except OSError:
                pass
        token = next(self._tokens)
        waiting = self._pierce[token] = queue.Queue()
        try:
            self._server(18, struct.pack("<I", token) + _s(user) + _s("P"))
            return waiting.get(timeout=20)
        except queue.Empty:
            raise SlskError("couldn't connect to that user (they may be behind a firewall, "
                            "and so are you). try another result.") from None
        finally:
            self._pierce.pop(token, None)

    # ---- search
    def search(self, query, on_results):
        """Ask the network. on_results(files) is called from other threads as answers arrive."""
        token = next(self._tokens)
        self._searches[token] = on_results
        self._server(26, struct.pack("<I", token) + _s(query))
        return token

    def stop_search(self, token=None):
        """Stop listening for one search's answers (or, with no token, for all of them)."""
        if token is None:
            self._searches = {}
        else:
            self._searches.pop(token, None)

    # ---- download
    def download(self, item, folder, on_progress=None, cancelled=lambda: False, wait=START_WAIT):
        """Fetch one search result into `folder`. Returns the saved Path.
        on_progress(bytes so far, total bytes, place in queue or None)."""
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        dest = _free_path(folder / safe_name(item["name"]))
        dl = _Download(item["user"], item["raw"], dest.with_name(dest.name + ".part"))
        with self._lock:
            self._downloads.append(dl)
        try:
            sock = self._peer(dl.user)
            try:
                _send_peer(sock, 43, _s(dl.raw))               # queue the file with them
            except OSError as exc:
                sock.close()
                raise SlskError("lost the connection to that user. try another result.") from exc
            threading.Thread(target=self._serve, args=(sock, dl.user, "P"), daemon=True).start()
            began = moved = time.monotonic()
            seen = 0
            while not dl.finished.wait(0.2):
                now = time.monotonic()
                if cancelled():
                    raise Cancelled("stopped.")
                if not self.connected:
                    raise SlskError(self.reason or "signed out.")
                if dl.got != seen:
                    seen, moved = dl.got, now
                if not dl.receiving and now - began > wait:
                    queued = f" (you're number {dl.place} in their queue)" if dl.place else ""
                    raise SlskError(f"that user didn't start sending within {wait} seconds"
                                    f"{queued}. try another result.")
                if dl.receiving and now - moved > STALL:
                    raise SlskError("the transfer stalled. try another result.")
                if on_progress:
                    on_progress(dl.got, dl.size, dl.place)
            if dl.error:
                raise SlskError(dl.error)
            os.replace(dl.part, dest)
            return dest
        except BaseException:
            dl.stop = True
            if dl.sock is not None:
                try:
                    dl.sock.close()                            # unblocks the receiving thread
                except OSError:
                    pass
            if dl.receiving:
                dl.finished.wait(5)
            try:
                os.remove(dl.part)
            except OSError:
                pass
            raise
        finally:
            with self._lock:
                if dl in self._downloads:
                    self._downloads.remove(dl)

    def _receive(self, sock, user):
        """A file connection: they send the transfer's token, we say where to start, bytes follow."""
        sock.settimeout(30)
        (token,) = struct.unpack("<I", _recv(sock, 4))
        mine = [dl for dl in self._downloads if dl.user == user]
        dl = next((d for d in mine if d.token == token), mine[0] if len(mine) == 1 else None)
        with self._lock:
            if dl is None or dl.receiving or dl.stop:
                return
            dl.receiving, dl.sock = True, sock
        try:
            sock.sendall(struct.pack("<Q", 0))
            with open(dl.part, "wb") as fh:
                while not dl.stop and (not dl.size or dl.got < dl.size):
                    chunk = sock.recv(65536 if not dl.size else min(65536, dl.size - dl.got))
                    if not chunk:
                        break
                    fh.write(chunk)
                    dl.got += len(chunk)
            if dl.size and dl.got < dl.size:
                dl.error = "the transfer was cut off part-way. try again or pick another result."
        except OSError:
            dl.error = "the transfer was cut off part-way. try again or pick another result."
        finally:
            dl.finished.set()


# -------------------------------------------------------------------- lists
TITLE_COLUMNS = ("song", "title", "track", "track name", "name")
ARTIST_COLUMNS = ("artist", "artists", "artist name", "artist name(s)")
SEARCH_SECS = 5                        # how long a list search listens for answers
TRIES = 3                              # how many results to try per track before moving on
WORKERS = 4                            # how many tracks a list run works on at once


def read_tracks(path):
    """[(artist, title), ...] from a csv with a song/title column and (ideally) an artist one."""
    with open(path, newline="", encoding="utf-8-sig", errors="replace") as fh:
        rows = list(csv.reader(fh))
    if not rows:
        raise SlskError("that csv is empty.")
    head = [cell.strip().lower() for cell in rows[0]]
    title = next((head.index(c) for c in TITLE_COLUMNS if c in head), None)
    artist = next((head.index(c) for c in ARTIST_COLUMNS if c in head), None)
    if title is None:
        raise SlskError('that csv needs a header row with a "Song" (or "Title") column, and '
                        'ideally an "Artist" one.')
    cell = lambda row, i: row[i].strip() if i is not None and i < len(row) else ""
    tracks = [(cell(row, artist), cell(row, title)) for row in rows[1:]]
    tracks = [t for t in tracks if t[1]]
    if not tracks:
        raise SlskError("no tracks found in that csv.")
    return tracks


def remix_ok(name, title):
    """spotifyseek's check: only take a remix when a remix was asked for, and the reverse."""
    return ("remix" in name.lower()) == ("remix" in title.lower())


def place_track(path, folder, stem):
    """Move a finished download to folder/stem.ext, replacing any earlier copy of that track
    (whatever its file type). Returns the new Path."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{stem}{Path(path).suffix.lower()}"
    for ext in AUDIO:
        old = folder / f"{stem}.{ext}"
        if old != target and old.exists():
            old.unlink()
    os.replace(path, target)
    return target


def batch(client, tracks, folder, prefer="", log=lambda text: None, cancelled=lambda: False,
          workers=WORKERS, record=lambda text: None):
    """Search for and download every (artist, title) into `folder`, `workers` tracks at a
    time, picking the way spotifyseek did. Files are named 'Artist - Title.ext'; tracks
    already there are skipped, so a list can be re-run to fill gaps.
    log(text) gets the live status; record(dict) gets one entry per track for a log:
    status, want, folder, plus item and path when saved or why and tried when not found.
    Returns (number saved or already there, [not got, with the reason])."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    todo = queue.Queue()
    for entry in enumerate(tracks):
        todo.put(entry)
    lock = threading.Lock()
    state = {"done": 0, "have": 0, "error": None}
    missing = {}                          # position in the list -> label
    active = {}                           # position in the list -> what that track is doing

    def report():
        with lock:
            doing = "; ".join(active[i] for i in sorted(active))
            log(f"{state['done']} of {len(tracks)} done. {doing}")

    def one(index, artist, title):
        """True if the track is now in the folder."""
        label = f"{artist} - {title}" if artist else title
        stem = safe_name(label)
        if any((folder / f"{stem}.{ext}").exists() for ext in AUDIO):
            record({"status": "already there", "want": label, "folder": str(folder)})
            return True
        short = title if len(title) <= 22 else title[:21] + "\u2026"
        active[index] = f"{short}: searching"
        report()
        found = []
        token = client.search(clean_query(f"{artist.split(',')[0]} {title}"), found.extend)
        try:
            until = time.monotonic() + SEARCH_SECS
            while time.monotonic() < until:
                if cancelled() or state["error"]:
                    raise Cancelled("stopped.")
                time.sleep(0.2)
        finally:
            client.stop_search(token)
        picks, users = [], set()
        for item in rank(list(found), prefer):                 # one result per sharer
            if remix_ok(item["name"], title) and item["user"] not in users:
                users.add(item["user"])
                picks.append(item)
        if not picks:
            usable = rank(list(found), prefer)
            why = ("no results" if not found else
                   f"{len(found)} results, but none was an audio file with a free slot" if not usable
                   else f"{len(usable)} results, but only remix/non-remix mismatches")
            missing[index] = f"{label}  ({why})"
            record({"status": "not found", "want": label, "folder": str(folder), "why": why})
            return False
        failures = []
        for item in picks[:TRIES]:
            def progress(got, total, place):
                text = f"{short}: {got / total:.0%}" if got and total else f"{short}: waiting"
                if active.get(index) != text:
                    active[index] = text
                    report()
            try:
                path = client.download(item, folder, progress,
                                       lambda: cancelled() or bool(state["error"]), wait=45)
            except Cancelled:
                raise
            except SlskError as exc:
                if not client.connected:
                    raise
                failures.append(f"{item['user']}: {exc}")
                continue
            final = folder / f"{stem}.{item['ext']}"
            os.replace(path, final)
            record({"status": "saved", "want": label, "folder": str(folder), "item": item,
                    "path": str(final)})
            return True
        why = f"{len(picks)} usable results, {len(failures)} tried, all failed"
        missing[index] = f"{label}  ({why})"
        record({"status": "not found", "want": label, "folder": str(folder), "why": why,
                "tried": failures})
        return False

    def worker():
        while not state["error"]:
            try:
                index, (artist, title) = todo.get_nowait()
            except queue.Empty:
                return
            try:
                got = one(index, artist, title)
            except Exception as exc:      # stopped, signed out, disk full: end the whole run
                with lock:
                    state["error"] = state["error"] or exc
                return
            finally:
                active.pop(index, None)
            with lock:
                state["done"] += 1
                state["have"] += got
            report()

    threads = [threading.Thread(target=worker, daemon=True)
               for _ in range(max(1, min(workers, len(tracks))))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    if state["error"]:
        raise state["error"]
    return state["have"], [missing[i] for i in sorted(missing)]


# -------------------------------------------------------------- saved login
def _dpapi(data, protect):
    """Windows' per-user encryption: only this Windows account can read it back."""
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.c_void_p)]

    crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    call = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    call.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                     ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    call.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    buffer = ctypes.create_string_buffer(data, len(data))
    source = Blob(len(data), ctypes.cast(buffer, ctypes.c_void_p))
    out = Blob()
    if not call(ctypes.byref(source), None, None, None, None, 0, ctypes.byref(out)):
        raise OSError("couldn't protect the password")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(out.pbData)


def load_login():
    """(username, password) as saved by save_login; empty strings for whatever is missing."""
    try:
        saved = json.loads(CONFIG.read_text(encoding="utf-8"))
        user = str(saved.get("user", ""))
    except (OSError, ValueError, AttributeError):
        return "", ""
    try:
        password = _dpapi(base64.b64decode(saved["password"]), False).decode("utf-8")
    except Exception:
        password = ""
    return user, password


def save_login(user, password):
    """Remember the login. The password is only kept where Windows can encrypt it for this
    account; elsewhere just the username is saved."""
    saved = {"user": user}
    if sys.platform == "win32":
        try:
            saved["password"] = base64.b64encode(_dpapi(password.encode("utf-8"), True)).decode("ascii")
        except Exception:
            pass
    try:
        CONFIG.parent.mkdir(parents=True, exist_ok=True)
        CONFIG.write_text(json.dumps(saved), encoding="utf-8")
    except OSError:
        pass


def forget_login():
    try:
        CONFIG.write_text("{}", encoding="utf-8")
    except OSError:
        pass
