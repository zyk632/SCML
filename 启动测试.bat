@echo off
chcp 65001 >nul
cd /d "%~dp0"
title SCML QQ Bot (official API v2)

echo ============================================================
echo   SCML QQ Bot - test build
echo ============================================================
echo.
echo   This window is the bot's console. Keep it open.
echo   - Stop: press Ctrl+C (graceful: drains replies, then exits)
echo   - Each QQ chat gets its own database automatically.
echo   - Logs: data\users\default\service\logs\
echo.
echo   Starting...
echo ============================================================
echo.

set PYTHONUNBUFFERED=1
set SCML_CONSOLE_ENCODING=utf-8
rem 2026-10-25: turn on the message model / topic lines for the RUNNING SERVICE only.
rem Kept out of .env on purpose: the test suite also reads config, and with the
rem switch on in .env the gate would start writing into data\ (it must stay offline
rem and side-effect free). Remove this line to go back to session-only memory.
set MESSAGE_MODEL_ENABLED=1
.venv\Scripts\python.exe run_service.py --user default --persona blue_fish --workers 4

echo.
echo ============================================================
echo   Service exited.
echo   If this was unexpected, check the log above.
echo ============================================================
pause >nul
