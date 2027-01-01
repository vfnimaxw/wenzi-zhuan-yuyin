@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul

if not exist ".venv\Scripts\python.exe" (
    echo Python environment not found. Create it first:
    echo   py -3.12 -m venv .venv
    echo If py is unavailable, use your Python 3.10+ full path with -m venv .venv
    pause
    exit /b 1
)

".venv\Scripts\python.exe" "%~dp0tts_player.py"
if errorlevel 1 pause
endlocal
