@echo off
call "%~dp0Review-WeChatBacklog.cmd" --recent-days 7
if not errorlevel 1 pause
