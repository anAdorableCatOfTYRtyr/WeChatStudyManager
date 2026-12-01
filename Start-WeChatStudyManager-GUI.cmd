@echo off
setlocal
pushd "%~dp0" || exit /b 1
if exist "data\gui-runtime.cmd" call "data\gui-runtime.cmd"
if defined WSM_GUI_PYTHON goto configured
if exist ".venv\Scripts\python.exe" (
    set "WSM_GUI_PYTHON=%CD%\.venv\Scripts\python.exe"
    goto configured
)
py -3.12 -B -c "import PySide6.QtWidgets" >nul 2>&1
if not errorlevel 1 (
    py -3.12 -B main.py --gui
    goto finish
)
py -3.11 -B -c "import PySide6.QtWidgets" >nul 2>&1
if not errorlevel 1 (
    py -3.11 -B main.py --gui
    goto finish
)
echo Install the GUI dependencies with Python 3.12 or 3.11:
echo py -3.12 -m pip install -r requirements-gui.txt
popd
if not defined WSM_SILENT_LAUNCH pause
exit /b 1

:configured
"%WSM_GUI_PYTHON%" -B main.py --gui
:finish
set "result=%errorlevel%"
popd
if not "%result%"=="0" if not defined WSM_SILENT_LAUNCH pause
exit /b %result%

