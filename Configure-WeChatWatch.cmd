@echo off
setlocal
set "PYTHONUTF8=1"
pushd "%~dp0" || exit /b 1
set "runner=python"
where py >nul 2>&1
if not errorlevel 1 set "runner=py -3"
%runner% -B configure_watch.py
set "result=%errorlevel%"
popd
pause
exit /b %result%
