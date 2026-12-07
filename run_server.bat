@echo off
title Pead MDT Clinical System Server (Development)
echo ========================================================
echo   Starting Paediatric Oncology MDT System (Django Dev)
echo   Local Address: http://127.0.0.1:8000/
echo   Note: Use run_production.bat + Waitress for LAN deployment.
echo ========================================================
echo.
set DJANGO_DEBUG=True
python manage.py runserver 127.0.0.1:8000
pause
