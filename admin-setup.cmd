@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Missing .venv\Scripts\python.exe
    pause
    exit /b 1
)
if not defined LOCALAPPDATA (
    echo LOCALAPPDATA is required for local setup.
    pause
    exit /b 1
)
if defined DD_ADMIN_DIR goto custom
if defined DD_ADMIN_TENANT goto custom
set "DD_ADMIN_DIR=%LOCALAPPDATA%\DataDog\tenant-demo"
set "DD_ADMIN_TENANT=tenant-demo"
:custom
set "PYTHONUTF8=1"
".venv\Scripts\python.exe" "tools\setup_admin.py"
set "RESULT=%ERRORLEVEL%"
if "%RESULT%"=="0" echo Restart the API with the local launcher to enable login.
pause
exit /b %RESULT%
