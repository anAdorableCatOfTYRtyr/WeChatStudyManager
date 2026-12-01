@echo off
setlocal
set "PYTHONUTF8=1"

pushd "%~dp0" || (
    echo Could not open the WeChatStudyManager project folder.
    pause
    exit /b 1
)

where py >nul 2>&1
if not errorlevel 1 (
    py -3 -B main.py --menu
) else (
    where python >nul 2>&1
    if errorlevel 1 (
        echo Python 3 was not found. Open the project in VS Code and select its Python interpreter.
        popd
        pause
        exit /b 1
    )
    python -B main.py --menu
)

set "result=%errorlevel%"
popd
if not "%result%"=="0" pause
exit /b %result%
