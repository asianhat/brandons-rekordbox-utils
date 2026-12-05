# brandon's rekordbox utils

Double-click `run.bat` (it installs anything missing into `.venv` first).
The home screen has a card per tool.

## save from sc / save from yt

1. Paste a track or playlist link and click **fetch**.
2. Click **download**. The audio downloads to a temporary folder while you edit the details.
3. Click **save** (greyed out until the download finishes). The tagged MP3 moves into
   `Music\SoundCloud` or `Music\YouTube`, or wherever "save to" points.

- Fetching another link before saving deletes the unsaved download.
- **Playlists:** every track keeps its own title and details. Anything you type into
  artist / album / genre / year / comment is applied to all of them. They are saved
  into a subfolder named after the playlist, with track numbers.
- **YouTube sign-in:** if YouTube asks you to sign in, sign in to YouTube in your normal
  browser, click "youtube sign-in" until it shows that browser, and try again. The app
  reuses that browser's sign-in; it never sees your password. Firefox is the most
  reliable; Chrome and Edge often block this on Windows, and usually need to be closed.

## save from slsk

Search Soulseek and download one result at a time.

1. Type your Soulseek username and password and click **sign in** (searching signs you
   in too). No account yet? Any unused name and a password of your choosing creates one.
2. Type an artist and title and click **search**. Results keep arriving for about twelve
   seconds. Only audio files from people with a free upload slot are listed, the fastest
   first. "prefer" puts one file type at the top.
3. Pick a row and click **download** (or double-click the row). The file is saved into
   `Music\Soulseek`, or wherever "save to" points. **stop** cancels it.

**A whole list:** click **csv list** and pick a csv with a header row containing a `Song`
(or `Title`) column and an `Artist` column; other columns are ignored. Four tracks are
worked on at a time (`WORKERS` in `slsk.py`). Each track is
searched for about five seconds and the fastest free-slot match is downloaded (up to
three sharers are tried; remixes are only taken when the title says remix). Files are
saved as `Artist - Title.ext` in a subfolder of "save to" named after the csv. Running the same csv again
skips what is already saved and retries the rest. **stop** ends the run.

**log** (top right) opens a table that updates while a list runs, one row per track:
time, status, what was wanted, what was downloaded (the artist and title from the file's
own tags, or its Soulseek file name if it has none) and who it came from. Tracks that
weren't found are in red with the reason. Click a row to see everything about it under
the table (the full file name, size, and why each sharer that was tried failed).

The last column is a button: **search** on a not-found track, **replace** on a saved one.
Either puts the track in the search box and searches so you can pick a result by hand;
the download then goes into that list's folder as `Artist - Title.ext`, taking the place
of the copy that was there (the old file is deleted). Click "show" to switch to the
not-found tracks only; **clear** empties the log. The log itself is `slsk.log` in this
folder (one JSON entry per line), and each list's misses are also written to
`not found.txt` in that list's folder.

- After a successful sign-in the login is remembered in
  `%APPDATA%\brandons-rekordbox-utils\soulseek.json`. The password is encrypted by Windows
  for your Windows account; delete that file to forget it.
- Close SoulseekQt / Nicotine+ first: an account can only be signed in from one place.
- If a download never starts, that person has you queued or can't be reached; pick
  another result. The app gives up after 90 seconds.
- Downloads are most reliable when port 2234 (TCP) is allowed through your firewall and
  forwarded on your router, but most work without that.

The search rules are from [spotifyseek](https://github.com/bdavs3/spotifyseek), without
its Spotify playlist half.

## spotify track analysis

rekordbox only analyses a streaming track once it is loaded onto a deck. This loads a
playlist for you, one track at a time, by pressing keys in rekordbox.

It presses rekordbox's default load shortcuts, Shift+Left (deck 1) and Shift+Right
(deck 2), so nothing needs setting up. If you have changed those, or want more decks,
assign Ctrl+1 / 2 / 3 / 4 to "Load to Deck 1-4" in rekordbox > Preferences > Keyboard
and switch "keys that load a track" in the app. Turn STEMS off on the decks.

Pick the playlist on the page. For a playlist in rekordbox's own tree, the app reads
rekordbox's library (read-only) to see how many tracks are still not analysed.

Each run: rekordbox in PERFORMANCE mode, open that playlist, sort it by **Key** so the
tracks with no key (the ones not analysed yet) are at the top, click the top track,
press **start**, and leave the mouse and keyboard alone.

A track jumps to the bottom of a Key-sorted list the moment it is analysed, and the
selection goes with it, so the tool never trusts where the selection is. Before every
load it goes back to the top and moves down past the tracks that are loaded and still
analysing, onto the first one that hasn't been loaded; it works out how many that is
from the library. It doesn't wait for analysis. If a key press gets lost, that track is
picked up on the next pass. A small box in the corner of the screen shows progress;
click it to stop. Switching to any other window also stops it. What it did is recorded
in `analyze.log` in this folder.

For a list that isn't a rekordbox playlist (for example browsing the Spotify tree
directly), pick "another list" and sort by # instead. Nothing can be skipped there: it
loads every row from the one you click, on a fixed timer ("seconds between loads").

The same thing runs without the app: `.venv\Scripts\python analyze.py --playlist Practice`
(`--help` lists the options)

## Sharing it

Double-click `build.bat`. It produces `dist\brandons-rekordbox-utils.exe`, a single
file that runs on Windows 10/11 without Python installed. Re-run it to refresh the exe
if downloads stop working (it picks up the latest yt-dlp).

If something misbehaves, `error.log` in this folder has the details.

Only download tracks you have the right to download.
