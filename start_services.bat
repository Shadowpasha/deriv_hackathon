@echo off
REM Startup script for UI Agent Testing API and Web Interface
REM This script starts both the FastAPI backend and Flask front-end

echo ================================================
echo UI Agent Testing - Starting Services
echo ================================================
echo.

REM Get the directory where this script is located
cd /d "%~dp0"

echo [1/2] Starting FastAPI Backend (Port 8000)...
echo.
start "FastAPI Backend" cmd /k "python api.py"

timeout /t 3 /nobreak >nul

echo [2/2] Starting Flask Front-end (Port 5000)...
echo.
start "Flask Frontend" cmd /k "cd front-end && python app.py"

echo.
echo ================================================
echo Services Started Successfully!
echo ================================================
echo FastAPI Backend: http://localhost:8000
echo FastAPI Docs:    http://localhost:8000/docs
echo Flask Frontend:  http://localhost:5000
echo ================================================
echo.
echo Press any key to exit (services will keep running)...
pause >nul
