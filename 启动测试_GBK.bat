@echo off
chcp 936 >nul
cd /d "%~dp0"
title SCML QQ Bot (GBK console fallback)

echo ============================================================
echo   SCML QQ Bot - test build (GBK console)
echo ============================================================
echo.
echo   Use this only if the normal launcher shows garbled Chinese.
echo   Stop: Ctrl+C
echo.

set SCML_CONSOLE_ENCODING=gbk
set PYTHONUNBUFFERED=1
rem 2026-10-25: same as the normal launcher -- service-only switch, not in .env.
set MESSAGE_MODEL_ENABLED=1
.venv\Scripts\python.exe run_service.py --user default --persona blue_fish --workers 4

echo.
echo   Service exited.
pause >nul
