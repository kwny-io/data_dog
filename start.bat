@echo off
rem ---------------------------------------------------------------------------
rem data_dog - double-click to start everything (Windows)
rem
rem Starts the backend API, the MuJoCo simulator console, and the Next.js UI,
rem then opens the browser at the UI. No terminal window, no typing.
rem
rem The window that appears is the launcher: three status rows, live log,
rem and Start / Stop / Open buttons. Closing it does NOT stop the services --
rem double-click this file again to reconnect to the running stack.
rem
rem All CMDPARSED TEXT STAYS ASCII ON PURPOSE.
rem   cmd reads a .bat byte-by-byte in the active codepage (936/GBK here). A
rem   UTF-8 Chinese comment can desync that decoder and split a line into stray
rem   commands. The Chinese UI text lives in tools/launcher.py, which Python
rem   reads as UTF-8.
rem
rem For the command-line version (start / stop / status / logs), use dev.bat.
rem ---------------------------------------------------------------------------
setlocal
cd /d "%~dp0"

set "PYW=%~dp0.venv\Scripts\pythonw.exe"
if exist "%PYW%" goto run

set "PY=%~dp0.venv\Scripts\python.exe"
if exist "%PY%" (
  echo [i] pythonw.exe not found in .venv; falling back to python.exe.
  echo     A console window will stay open behind the launcher.
  "%PY%" "%~dp0tools\launcher.py"
  exit /b %ERRORLEVEL%
)

echo [x] No Python virtualenv found at .venv
echo     Create it first:
echo         python -m venv .venv
echo         .venv\Scripts\python -m pip install -e .[dev]
exit /b 9

:run
rem start /b? No: we want pythonw detached from this cmd, and cmd must exit
rem immediately so no console lingers. pythonw already has no console.
start "" "%PYW%" "%~dp0tools\launcher.py"
exit /b 0
