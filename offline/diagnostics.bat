@echo off
chcp 65001 >nul
cd /d "%~dp0"
"runtime\python\python.exe" launcher.py diagnostics %*
exit /b %errorlevel%
