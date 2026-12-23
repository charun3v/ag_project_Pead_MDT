@echo off
pushd "%~dp0"
title Pead MDT Clinical System Server (Development)
echo ========================================================
echo   Starting Paediatric Oncology MDT System (Django Dev)
echo   Local Address: http://127.0.0.1:8002/
echo   Note: Use run_production.bat + Waitress for LAN deployment.
echo ========================================================
echo.
set "PY_EXE=python"
if exist "%~dp0.venv\Scripts\python.exe" (
    set "PY_EXE=%~dp0.venv\Scripts\python.exe"
) else if exist "%~dp0venv\Scripts\python.exe" (
    set "PY_EXE=%~dp0venv\Scripts\python.exe"
) else if exist "%LOCALAPPDATA%\Python\pythoncore-3.15-64\python.exe" (
    set "PY_EXE=%LOCALAPPDATA%\Python\pythoncore-3.15-64\python.exe"
) else if exist "%LOCALAPPDATA%\Python\bin\python.exe" (
    set "PY_EXE=%LOCALAPPDATA%\Python\bin\python.exe"
)
set DJANGO_DEBUG=True
"%PY_EXE%" manage.py migrate --noinput
"%PY_EXE%" manage.py runserver 127.0.0.1:8002
popd
pause
