@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\pythonw.exe" (
    echo Python environment not found. Please keep the .venv folder next to this file.
    pause
    exit /b 1
)

start "" ".venv\Scripts\pythonw.exe" "%~dp0tts_player.py"
endlocal
