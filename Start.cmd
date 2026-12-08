@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if not exist ".venv\Scripts\python.exe" (
  python -m venv .venv || exit /b 1
)
if not exist ".venv\Scripts\mopple-hoard.exe" (
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt || exit /b 1
  ".venv\Scripts\python.exe" -m pip install "fastembed>=0.5"
)
".venv\Scripts\python.exe" -m mopple_hoard %* --no-browser
exit /b %errorlevel%
