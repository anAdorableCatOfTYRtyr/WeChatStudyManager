@echo off
setlocal
set "PYTHONUTF8=1"
pushd "%~dp0" || exit /b 1
for %%F in (watch-source.txt watch-destination.txt) do (
    if not exist "%%F" (
        echo Missing %%F. See README.md for setup.
        popd
        pause
        exit /b 1
    )
)
if exist "data\gui-runtime.cmd" call "data\gui-runtime.cmd"
if not defined WSM_GUI_PYTHON if exist ".venv\Scripts\python.exe" set "WSM_GUI_PYTHON=%CD%\.venv\Scripts\python.exe"
set "watch_check="
set "watch_zip="
if /i "%~1"=="--archive-zip" set "watch_zip=1"
if /i "%~1"=="--check" set "watch_check=1"
if defined WSM_GUI_PYTHON (
    set runner="%WSM_GUI_PYTHON%"
) else (
    set "runner=python"
    py -3.11 -B -c "import PySide6, watchdog" >nul 2>&1
    if not errorlevel 1 set "runner=py -3.11"
    py -3.12 -B -c "import PySide6, watchdog" >nul 2>&1
    if not errorlevel 1 set "runner=py -3.12"
)
%runner% -B -c "import os, sys; from pathlib import Path; from watch_downloads import main; sys.argv = ['watch_downloads.py', Path('watch-source.txt').read_text(encoding='utf-16').strip(), Path('watch-destination.txt').read_text(encoding='utf-16').strip()]; sys.argv.extend(['--check'] if os.environ.get('watch_check') else ['--archive-zip'] if os.environ.get('watch_zip') else ['--popup']); main()"
set "result=%errorlevel%"
popd
if not "%result%"=="0" pause
exit /b %result%
