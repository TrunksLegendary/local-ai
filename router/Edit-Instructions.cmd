@echo off
cd /d "%~dp0"
if not exist "my-page" mkdir "my-page"
if not exist "my-page\instructions.txt" copy "page\instructions.txt" "my-page\instructions.txt" >nul
if not exist "my-page\instructions.txt" goto missing
start "" notepad.exe "my-page\instructions.txt"
exit /b

:missing
echo The instructions file could not be created in this folder:
echo   %~dp0my-page
pause
exit /b 1
