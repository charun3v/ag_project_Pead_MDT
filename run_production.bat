@echo off
title Pead MDT Production Server (Waitress)
echo ========================================================
echo   Starting Paediatric Oncology MDT (Waitress WSGI)
echo   Static files: WhiteNoise  ^|  Config: .env
echo ========================================================
echo.
python manage.py collectstatic --noinput
python manage.py check --deploy --fail-level ERROR
if "%WAITRESS_HOST%"=="" set WAITRESS_HOST=127.0.0.1
if "%WAITRESS_PORT%"=="" set WAITRESS_PORT=8002
if "%WAITRESS_THREADS%"=="" set WAITRESS_THREADS=16
echo   Local Address: http://%WAITRESS_HOST%:%WAITRESS_PORT%/
echo.
python -m waitress --host=%WAITRESS_HOST% --port=%WAITRESS_PORT% --threads=%WAITRESS_THREADS% config.wsgi:application
pause
