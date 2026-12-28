@echo off
chcp 65001 >nul
cd /d "%~dp0"
"runtime\python\python.exe" launcher.py admin %*
set result=%errorlevel%
pause
exit /b %result%
