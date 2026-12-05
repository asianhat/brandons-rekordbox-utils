@echo off
cd /d "%~dp0"
if not exist .venv (
  python -m venv .venv || goto :err
)
echo Installing build tools, this can take a few minutes...
.venv\Scripts\python -m pip install -U -r requirements.txt pyinstaller || goto :err
.venv\Scripts\python -m pip install -U deno
echo Building the exe, this takes a few more minutes...
.venv\Scripts\python build.py || goto :err
echo.
echo Done. Your exe is dist\brandons-rekordbox-utils.exe
explorer dist
pause
exit /b
:err
echo.
echo Build failed. Copy the error above and send it to Claude.
pause
