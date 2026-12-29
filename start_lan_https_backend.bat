@echo off
setlocal
cd /d "%~dp0"

set PORT=18001
set SERVER_IP=192.168.5.99
set DJANGO_URL_PREFIX=/pead_db
set DJANGO_HTTPS=True

title Pead MDT HTTPS Backend (Waitress - 127.0.0.1:%PORT% -> https://%SERVER_IP%%DJANGO_URL_PREFIX%/)

echo ==================================================================
echo   Paediatric Oncology MDT — Waitress HTTPS Backend (/pead_db)
echo ==================================================================

if not exist ".venv\Scripts\python.exe" (
    echo [1/4] Creating Python virtual environment...
    py -m venv .venv
    if errorlevel 1 (
        echo ERROR: Failed to create .venv. Ensure Python 3.11+ is installed.
        pause
        exit /b 1
    )
    ".venv\Scripts\python.exe" -m pip install --upgrade pip
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
) else (
    echo [1/4] Using existing .venv...
)

echo [2/4] Running migrations and collecting static files...
".venv\Scripts\python.exe" manage.py migrate --noinput
".venv\Scripts\python.exe" manage.py collectstatic --noinput
".venv\Scripts\python.exe" manage.py check --deploy --fail-level ERROR

echo [3/4] Stopping any previous backend on 127.0.0.1:%PORT%...
powershell -NoProfile -Command "Get-NetTCPConnection -LocalPort %PORT% -State Listen -ErrorAction SilentlyContinue | ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }"
timeout /t 1 /nobreak >nul

echo [4/4] Starting Waitress on 127.0.0.1:%PORT% for https://%SERVER_IP%%DJANGO_URL_PREFIX%/ ...
".venv\Scripts\python.exe" -m waitress --host=127.0.0.1 --port=%PORT% --threads=16 --connection-limit=1000 config.wsgi:application
pause
