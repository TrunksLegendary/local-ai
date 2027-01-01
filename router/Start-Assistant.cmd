@echo off
title My assistant - close this window to stop it
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" goto missing
".venv\Scripts\python.exe" -m assistant serve --open
if errorlevel 1 pause
exit /b

:missing
echo The router's Python libraries are missing from this folder:
echo   %~dp0
echo Follow the setup steps in README.md, then try again.
pause
exit /b 1
