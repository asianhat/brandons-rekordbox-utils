"""Fetching, downloading and tagging tracks and playlists (SoundCloud / YouTube) via yt-dlp.

Downloads land in a temporary folder first. Nothing reaches the music folder until save().
"""
import io
import re
import shutil
import sys
import tempfile
import threading
from pathlib import Path

FIELDS = ["Title", "Artist", "Album", "Genre", "Year", "Comment"]
NAMES = {"sc": "SoundCloud", "yt": "YouTube"}
MUSIC_DIR = Path.home() / "Music"
TEMP_ROOT = Path(tempfile.gettempdir()) / "brandons-rekordbox-utils"
BROWSERS = ("none", "firefox", "chrome", "edge", "brave")   # where to borrow a YouTube sign-in from

_lock = threading.Lock()
_loaded = False


class Cancelled(Exception):
    pass


def load():
    """Import the heavy libraries once (kept out of start-up so the intro stays smooth)."""
    global _loaded, yt_dlp, imageio_ffmpeg, EasyID3, MP3, ID3, COMM, APIC
    with _lock:
        if _loaded:
            return
        import imageio_ffmpeg
        import yt_dlp
        from mutagen.easyid3 import EasyID3
        from mutagen.id3 import APIC, COMM, ID3
        from mutagen.mp3 import MP3
        _loaded = True


# ------------------------------------------------------------------ options
def find_deno():
    """YouTube needs a JavaScript runtime. Look for the Deno that ships with this app."""
    name = "deno.exe" if sys.platform == "win32" else "deno"
    spots = []
    if getattr(sys, "_MEIPASS", None):                       # inside the built exe
        spots.append(Path(sys._MEIPASS) / name)
    scripts = Path(sys.executable).parent                    # the venv's Scripts folder
    spots.append(scripts / name)
    for site in (scripts.parent / "Lib" / "site-packages" / "deno",):
        if site.is_dir():
            spots.extend(site.rglob(name))
    for spot in spots:
        try:
            if spot.is_file() and spot.stat().st_size > 5_000_000:   # the real binary, not a launcher
                return str(spot)
        except OSError:
            pass
    return shutil.which("deno")


def base_opts(browser="none"):
    runtimes = {"deno": {"path": find_deno()} if find_deno() else {}}
    if shutil.which("node"):
        runtimes["node"] = {}
    opts = {"quiet": True, "no_warnings": True, "noplaylist": True, "js_runtimes": runtimes}
    if browser and browser != "none":
        opts["cookiesfrombrowser"] = (browser,)              # reuse the sign-in from that browser
    return opts


def friendly(exc):
    """Turn the common yt-dlp failures into something a person can act on."""
    text = re.sub(r"\x1b\[[0-9;]*m", "", str(exc)).replace("ERROR: ", "").strip()
    low = text.lower()
    if "sign in" in low or "login required" in low or "confirm your age" in low:
        return ("youtube wants you signed in for this one. sign in to youtube in firefox, chrome, "
                "edge or brave, pick that browser under 'youtube sign-in', then try again.")
    if "cookie" in low:
        return ("couldn't read the sign-in from that browser. close the browser completely and "
                "try again. if it still fails, sign in with firefox and pick firefox instead "
                "(chrome and edge often block this on windows).\n\n" + text)
    return text or exc.__class__.__name__


# ------------------------------------------------------------------ details
def track_details(info, fallback_url=""):
    title = info.get("title") or ""
    artist = info.get("artist") or info.get("creator") or info.get("uploader") or ""
    artist = re.sub(r"\s+-\s+Topic$", "", artist)
    if info.get("track") and info.get("artist"):             # proper music metadata
        title = info["track"]
    elif " - " in title:                                     # uploads named "Artist - Title"
        artist, title = [p.strip() for p in title.split(" - ", 1)]
    year = info.get("release_year") or (info.get("release_date") or info.get("upload_date") or "")[:4]
    genre = info.get("genre") or ""
    if isinstance(genre, (list, tuple)):
        genre = ", ".join(genre)
    return {
        "Title": title,
        "Artist": artist,
        "Album": info.get("album") or "",
        "Genre": genre,
        "Year": str(year or ""),
        "Comment": info.get("webpage_url") or info.get("original_url") or fallback_url,
    }


def fetch(url, browser="none"):
    """Look a link up without downloading. Works for a single track or a playlist/set."""
    load()
    opts = dict(base_opts(browser), extract_flat="in_playlist", skip_download=True)
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    if info.get("_type") == "playlist":
        count = len([e for e in (info.get("entries") or []) if e])
        name = info.get("title") or "playlist"
        blank = dict.fromkeys(FIELDS, "")
        blank["Album"] = name
        return {"playlist": True, "count": count, "name": name, "details": blank}
    return {"playlist": False, "count": 1, "name": "", "details": track_details(info, url)}


# ----------------------------------------------------------------- download
def _flatten(info):
    if not info:
        return
    if info.get("_type") == "playlist":
        for entry in info.get("entries") or []:
            yield from _flatten(entry)
    else:
        yield info


def download(url, folder, browser="none", on_progress=None, cancelled=lambda: False, playlist=False):
    """Download to `folder` as mp3 (with artwork). Returns [{"path", "details"}, ...]."""
    load()
    folder.mkdir(parents=True, exist_ok=True)

    def hook(d):
        if cancelled():
            raise yt_dlp.utils.DownloadCancelled("cancelled")
        if on_progress and d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            done = d.get("downloaded_bytes") or 0
            meta = d.get("info_dict") or {}
            on_progress(done / total if total else None,
                        meta.get("playlist_index"), meta.get("n_entries") or meta.get("playlist_count"))

    opts = dict(base_opts(browser), **{
        "format": "bestaudio/best",
        "outtmpl": str(folder / "%(autonumber)05d-%(id)s.%(ext)s"),
        "ffmpeg_location": imageio_ffmpeg.get_ffmpeg_exe(),
        "writethumbnail": True,
        "ignoreerrors": playlist,                 # one dead track shouldn't sink a whole playlist
        "progress_hooks": [hook],
        "postprocessors": [
            {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "0"},
            {"key": "FFmpegThumbnailsConvertor", "format": "jpg"},
            {"key": "EmbedThumbnail"},
        ],
    })
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
    except yt_dlp.utils.DownloadCancelled:
        raise Cancelled() from None
    if cancelled():
        raise Cancelled()

    items = []
    for entry in _flatten(info):
        files = entry.get("requested_downloads") or []
        path = Path(files[0].get("filepath") or "") if files else None
        if path and path.suffix.lower() != ".mp3" and path.with_suffix(".mp3").exists():
            path = path.with_suffix(".mp3")
        if path and path.is_file():
            items.append({"path": path, "details": track_details(entry, url)})
    if not items:
        raise RuntimeError("nothing could be downloaded from that link.")
    return items


# --------------------------------------------------------------------- save
def safe_name(text):
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", text).strip(" .") or "track"


def _square_artwork(path):
    """YouTube thumbnails are widescreen; crop the embedded cover to a square."""
    from PIL import Image
    id3 = ID3(path)
    pictures = id3.getall("APIC")
    if not pictures:
        return
    img = Image.open(io.BytesIO(pictures[0].data))
    w, h = img.size
    if w == h:
        return
    s = min(w, h)
    left, top = (w - s) // 2, (h - s) // 2
    out = io.BytesIO()
    img.crop((left, top, left + s, top + s)).convert("RGB").save(out, "JPEG", quality=92)
    id3.setall("APIC", [APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=out.getvalue())])
    id3.save()


def write_tags(path, d, square_art=False):
    try:
        tags = EasyID3(path)
    except Exception:
        audio = MP3(path)
        audio.add_tags()
        audio.save()
        tags = EasyID3(path)
    for key, field in (("title", "Title"), ("artist", "Artist"), ("album", "Album"),
                       ("genre", "Genre"), ("date", "Year"), ("tracknumber", "Track")):
        if d.get(field):
            tags[key] = d[field]
        elif key in tags:
            del tags[key]
    tags.save()
    if d.get("Comment"):
        id3 = ID3(path)
        id3.setall("COMM", [COMM(encoding=3, lang="eng", desc="", text=d["Comment"])])
        id3.save()
    if square_art:
        try:
            _square_artwork(path)
        except Exception:
            pass                                  # cosmetic only


def save(items, form, folder, playlist=None, square_art=False):
    """Tag the downloaded files and move them into the music folder.

    Single track: the form is used as-is.
    Playlist: each track keeps its own details; any form field that is filled in
    overrides that field on every track. Files go in a subfolder named after the playlist.
    """
    load()
    target = Path(folder) / safe_name(playlist) if playlist else Path(folder)
    target.mkdir(parents=True, exist_ok=True)
    saved = []
    for number, item in enumerate(items, start=1):
        if playlist:
            d = dict(item["details"])
            for field in ("Artist", "Album", "Genre", "Year", "Comment"):
                if form.get(field):
                    d[field] = form[field]
            d["Track"] = str(number)
        else:
            d = dict(form)
        write_tags(item["path"], d, square_art)
        name = safe_name(" - ".join(p for p in (d.get("Artist"), d.get("Title")) if p))
        dest = target / f"{name}.mp3"
        if dest.exists():
            dest.unlink()
        shutil.move(str(item["path"]), str(dest))
        saved.append(dest)
    return target, saved


def discard(folder):
    """Delete a temporary download folder."""
    if folder and TEMP_ROOT in Path(folder).parents:
        shutil.rmtree(folder, ignore_errors=True)


def cleanup():
    shutil.rmtree(TEMP_ROOT, ignore_errors=True)
