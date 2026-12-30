@echo off
chcp 65001 >nul
cd /d "%~dp0"
title SCML QQ Bot - stop

echo ============================================================
echo   Stopping SCML QQ Bot...
echo   It will finish in-flight replies, consolidate, then exit.
echo ============================================================
echo.

.venv\Scripts\python.exe tools\service_ctl.py stop

echo.
pause >nul
