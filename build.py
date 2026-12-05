"""Build dist\\brandons-rekordbox-utils.exe. Run build.bat rather than this directly."""
import os

import PyInstaller.__main__

import media

args = ["--noconfirm", "--clean", "--onefile", "--windowed",
        "--name", "brandons-rekordbox-utils",
        "--collect-all", "imageio_ffmpeg"]            # carries ffmpeg
try:
    import yt_dlp_ejs  # noqa: F401  (YouTube support scripts)
    args += ["--collect-all", "yt_dlp_ejs"]
except ImportError:
    print("note: yt-dlp-ejs is not installed; YouTube downloads may not work in the exe.")
deno = media.find_deno()
if deno:
    args += ["--add-binary", f"{deno}{os.pathsep}."]   # JavaScript runtime YouTube needs
else:
    print("note: deno was not found; YouTube downloads in the exe will need Deno or Node "
          "installed on the computer it runs on.")
PyInstaller.__main__.run(args + ["app.py"])
