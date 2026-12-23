@echo off
pushd "%~dp0"
title Pead MDT Production Server (Waitress)
echo ========================================================
echo   Starting Paediatric Oncology MDT (Waitress WSGI)
echo   Static files: WhiteNoise  ^|  Config: .env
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
"%PY_EXE%" manage.py migrate --noinput
"%PY_EXE%" manage.py collectstatic --noinput
"%PY_EXE%" manage.py check --deploy --fail-level ERROR
if "%WAITRESS_HOST%"=="" set WAITRESS_HOST=127.0.0.1
if "%WAITRESS_PORT%"=="" set WAITRESS_PORT=8002
if "%WAITRESS_THREADS%"=="" set WAITRESS_THREADS=16
echo   Local Address: http://%WAITRESS_HOST%:%WAITRESS_PORT%/
echo.
"%PY_EXE%" -m waitress --host=%WAITRESS_HOST% --port=%WAITRESS_PORT% --threads=%WAITRESS_THREADS% config.wsgi:application
popd
pause
