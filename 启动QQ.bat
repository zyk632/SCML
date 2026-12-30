@echo off
cd /d "%~dp0"
setlocal

echo ============================================================
echo   SCML - QQ Bot (official API v2)
echo ============================================================
echo.
echo   Before start, make sure .env has:
echo     1. QQ_BOT_APPID / QQ_BOT_SECRET   (from https://q.qq.com)
echo     2. LLM_API_KEY
echo.
echo   No QQ client needed. No NapCat / Lagrange.
echo.

set /p SCML_USER=User name (Enter = default):
if "%SCML_USER%"=="" set SCML_USER=default

echo.
echo   Personas:
for %%f in (personas\*.md) do echo     - %%~nf
echo.
set /p SCML_PERSONA=Persona (Enter = blue_fish):
if "%SCML_PERSONA%"=="" set SCML_PERSONA=blue_fish

echo.
set /p SCML_WORKERS=Concurrent chats (Enter = 4):
if "%SCML_WORKERS%"=="" set SCML_WORKERS=4

echo.
echo   User    : %SCML_USER%
echo   Persona : %SCML_PERSONA%
echo   Workers : %SCML_WORKERS%
echo   Data    : data\users\%SCML_USER%\
echo.
echo   Stop   : Ctrl+C
echo   Status : .venv\Scripts\python.exe tools\service_ctl.py status
echo   Update : .venv\Scripts\python.exe tools\service_ctl.py reload
echo ============================================================
echo.

.venv\Scripts\python.exe run_service.py --user "%SCML_USER%" --persona "%SCML_PERSONA%" --workers %SCML_WORKERS%

echo.
echo   Service exited.
pause
