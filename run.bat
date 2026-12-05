@echo off
cd /d "%~dp0"
if not exist .venv (
  echo First run: setting up...
  python -m venv .venv || goto :err
)
.venv\Scripts\python -c "import PIL, yt_dlp, mutagen, imageio_ffmpeg, yt_dlp_ejs, cryptography" 2>nul
if errorlevel 1 (
  echo Installing dependencies, this can take a few minutes...
  .venv\Scripts\python -m pip install -U -r requirements.txt || goto :err
  .venv\Scripts\python -m pip install deno
)
start "" .venv\Scripts\pythonw app.py
exit /b
:err
echo Setup failed. Make sure Python 3.10+ is installed and on PATH.
pause
