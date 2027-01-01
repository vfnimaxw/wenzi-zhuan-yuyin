@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul

if not exist ".venv\Scripts\python.exe" (
    echo First run: preparing the local Python environment...
    powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup_env.ps1"
    if errorlevel 1 (
        echo.
        echo Could not prepare the Python environment. See the message above.
        pause
        exit /b 1
    )
)

if not exist ".venv\Scripts\python.exe" (
    echo Python environment is missing. See README.md.
    pause
    exit /b 1
)

".venv\Scripts\python.exe" "%~dp0tts_player.py"
if errorlevel 1 pause
endlocal
