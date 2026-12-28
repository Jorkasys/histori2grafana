@echo off
chcp 65001 >nul
if /i "%~1"=="--root" goto external
"%~dp0runtime\python\python.exe" "%~dp0maintenance.py" update --root "%~dp0." %*
exit /b %errorlevel%
:external
if "%~2"=="" exit /b 2
"%~2\runtime\python\python.exe" "%~dp0maintenance.py" update %*
exit /b %errorlevel%
