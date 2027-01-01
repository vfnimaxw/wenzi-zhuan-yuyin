@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul

if not exist ".venv\Scripts\python.exe" (
    echo Python environment not found. Please keep the .venv folder next to this file.
    pause
    exit /b 1
)

".venv\Scripts\python.exe" "%~dp0tts_player.py"
if errorlevel 1 pause
endlocal
