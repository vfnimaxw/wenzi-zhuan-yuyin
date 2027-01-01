@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\pythonw.exe" (
    echo Python environment not found. Create it first:
    echo   py -3.12 -m venv .venv
    echo If py is unavailable, use your Python 3.10+ full path with -m venv .venv
    pause
    exit /b 1
)

start "" ".venv\Scripts\pythonw.exe" "%~dp0tts_player.py"
endlocal
