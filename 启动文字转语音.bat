@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\pythonw.exe" (
    echo First run: preparing the local Python environment...
    powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup_env.ps1"
    if errorlevel 1 (
        echo.
        echo Could not prepare the Python environment. See the message above.
        pause
        exit /b 1
    )
)

if not exist ".venv\Scripts\pythonw.exe" (
    echo Python environment is missing. See README.md.
    pause
    exit /b 1
)

start "" ".venv\Scripts\pythonw.exe" "%~dp0tts_player.py"
endlocal
