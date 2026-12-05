"""Read-only look at rekordbox's library (master.db) while rekordbox is running.

Used to find out which tracks in a playlist are already analysed. Nothing is ever
written: the encrypted database file (and its write-ahead log) is read into memory,
decrypted there, and queried as a snapshot.
"""
import hashlib
import os
import sqlite3
import struct
import tempfile
import time
from pathlib import Path

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

DB_PATH = Path(os.environ.get("REKORDBOX_DB")
               or Path(os.environ.get("APPDATA", "")) / "Pioneer" / "rekordbox" / "master.db")
# rekordbox 6/7 encrypts master.db with SQLCipher 4 using this fixed passphrase
# (the same one open-source tools such as pyrekordbox use).
PASSPHRASE = b"402fd482c38817c35ffa8ffb8c7d93143b749e7d315df7a81732a1ff43608497"
PAGE, RESERVED = 4096, 80              # SQLCipher 4 defaults: page size, IV + HMAC at the end
NOT_ANALYSED = "coalesce(ct.Analysed, 0) = 0 and coalesce(ct.BPM, 0) = 0"

_keys = {}                             # salt -> derived key (the derivation is slow on purpose)


def _key(salt):
    if salt not in _keys:
        _keys[salt] = hashlib.pbkdf2_hmac("sha512", PASSPHRASE, salt, 256000, 32)
    return _keys[salt]


def _plain_database():
    """The current contents of master.db, decrypted, as bytes of an ordinary SQLite file."""
    data = DB_PATH.read_bytes()
    if len(data) < PAGE:
        raise RuntimeError("rekordbox's library file looks empty.")
    key = _key(data[:16])
    pages = {i + 1: data[i * PAGE:(i + 1) * PAGE] for i in range(len(data) // PAGE)}

    # Recent changes live in the write-ahead log until rekordbox checkpoints it.
    try:
        wal = Path(str(DB_PATH) + "-wal").read_bytes()
    except OSError:
        wal = b""
    if len(wal) > 32:
        salts = wal[16:24]
        pending, pos, size = {}, 32, None
        while pos + 24 + PAGE <= len(wal):
            page_no, commit = struct.unpack(">II", wal[pos:pos + 8])
            if wal[pos + 8:pos + 16] != salts:           # left over from before the last checkpoint
                break
            pending[page_no] = wal[pos + 24:pos + 24 + PAGE]
            if commit:                                    # only whole transactions count
                pages.update(pending)
                pending, size = {}, commit
            pos += 24 + PAGE
        if size:
            pages = {no: page for no, page in pages.items() if no <= size}

    out = bytearray()
    for no in range(1, max(pages) + 1):
        page = pages.get(no)
        if page is None:
            out += bytes(PAGE)
            continue
        start = 16 if no == 1 else 0                      # page 1 starts with the salt
        iv = page[PAGE - RESERVED:PAGE - RESERVED + 16]
        decryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
        plain = decryptor.update(page[start:PAGE - RESERVED]) + decryptor.finalize()
        out += (b"SQLite format 3\x00" if no == 1 else b"") + plain + page[PAGE - RESERVED:]
    out[18] = out[19] = 1                                 # plain rollback-journal mode: no WAL needed
    return bytes(out)


def snapshot():
    """An in-memory sqlite3 connection holding a copy of the library as it is right now."""
    if not DB_PATH.is_file():
        raise RuntimeError("couldn't find rekordbox's library (master.db).")
    error = None
    for _ in range(4):                                    # rekordbox may be mid-write: try again
        try:
            data = _plain_database()
            conn = sqlite3.connect(":memory:")
            if hasattr(conn, "deserialize"):              # Python 3.11+
                conn.deserialize(data)
            else:
                conn.close()
                handle, name = tempfile.mkstemp(suffix=".db")
                os.write(handle, data)
                os.close(handle)
                disk = sqlite3.connect(name)
                conn = sqlite3.connect(":memory:")
                disk.backup(conn)
                disk.close()
                os.unlink(name)
            conn.execute("select count(*) from djmdContent").fetchone()
            return conn
        except (sqlite3.Error, OSError, ValueError) as exc:
            error = exc
            time.sleep(0.3)
    raise RuntimeError(f"couldn't read rekordbox's library: {error}")


def playlists():
    """Playlists that contain tracks: [{"id", "name", "total", "left"}], `left` = not analysed yet."""
    conn = snapshot()
    try:
        rows = conn.execute(f"""
            select p.ID, p.Name, count(*), sum(case when {NOT_ANALYSED} then 1 else 0 end)
            from djmdPlaylist p
            join djmdSongPlaylist sp on sp.PlaylistID = p.ID
            join djmdContent ct on ct.ID = sp.ContentID
            where coalesce(p.rb_local_deleted, 0) = 0 and coalesce(sp.rb_local_deleted, 0) = 0
            group by p.ID order by p.Seq""").fetchall()
    finally:
        conn.close()
    return [{"id": r[0], "name": r[1] or "untitled", "total": r[2], "left": r[3] or 0} for r in rows]


def playlist_tracks(playlist_id):
    """The playlist's rows in # order: [{"id", "analysed", "stamp"}].

    `stamp` is when rekordbox last touched the track. It changes when the track is loaded
    onto a deck, which is how the analyser can tell which row really got loaded.
    """
    conn = snapshot()
    try:
        rows = conn.execute(f"""
            select sp.ContentID, not ({NOT_ANALYSED}), ct.updated_at
            from djmdSongPlaylist sp join djmdContent ct on ct.ID = sp.ContentID
            where sp.PlaylistID = ? and coalesce(sp.rb_local_deleted, 0) = 0
            order by sp.TrackNo""", (str(playlist_id),)).fetchall()
    finally:
        conn.close()
    return [{"id": r[0], "analysed": bool(r[1]), "stamp": r[2]} for r in rows]


def analysed_ids(playlist_id):
    return {row["id"] for row in playlist_tracks(playlist_id) if row["analysed"]}


if __name__ == "__main__":
    for p in playlists():
        print(f'{p["name"]}: {p["left"]} of {p["total"]} not analysed yet')
