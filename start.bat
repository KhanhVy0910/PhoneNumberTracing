@echo off
setlocal enabledelayedexpansion
title PhoneScope - Local Phone OSINT & Exposure Scanner

cd /d "%~dp0"

echo ========================================================
echo   PhoneScope - Local Phone OSINT ^& Exposure Scanner
echo ========================================================
echo.

where python >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python is not installed or not found in PATH.
    echo Please install Python 3.11+ from https://www.python.org/downloads/
    pause
    exit /b 1
)

for /f "tokens=2 delims= " %%v in ('python --version 2^>^&1') do set PY_VER=%%v
echo [INFO] Found Python %PY_VER%

if not exist ".venv\Scripts\python.exe" (
    echo [INFO] Creating virtual environment in .venv...
    python -m venv .venv
    if errorlevel 1 (
        echo [ERROR] Failed to create virtual environment.
        pause
        exit /b 1
    )
)

call ".venv\Scripts\activate.bat"
if errorlevel 1 (
    echo [ERROR] Failed to activate virtual environment.
    pause
    exit /b 1
)

".venv\Scripts\python.exe" -c "import fastapi, uvicorn, sqlalchemy, httpx, bs4, phonenumbers" >nul 2>&1
if errorlevel 1 (
    echo [INFO] Installing dependencies from requirements.txt...
    ".venv\Scripts\pip.exe" install -r requirements.txt
    if errorlevel 1 (
        echo [ERROR] Dependency installation failed.
        pause
        exit /b 1
    )
)

if not exist ".env" (
    if exist ".env.example" (
        copy /Y ".env.example" ".env" >nul
        echo [INFO] Created .env from .env.example
    )
)

if not exist "data" mkdir "data"

echo.
echo [READY] Launching PhoneScope server...
echo [URL]   http://127.0.0.1:8000
echo [STOP]  Press Ctrl+C to stop the server.
echo.

".venv\Scripts\python.exe" run.py
if errorlevel 1 (
    echo.
    echo [ERROR] PhoneScope exited unexpectedly.
    pause
    exit /b 1
)
