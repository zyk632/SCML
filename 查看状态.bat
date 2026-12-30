@echo off
chcp 65001 >nul
cd /d "%~dp0"
title SCML QQ Bot - status

echo ============================================================
echo   SCML QQ Bot status
echo ============================================================
echo.

.venv\Scripts\python.exe tools\service_ctl.py status

echo.
pause >nul
