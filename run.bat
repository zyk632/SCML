@echo off
REM SCML launcher. ASCII ONLY -- do not put Chinese in this file, and do not
REM reference Chinese file names from here.
REM Reason: cmd.exe reads .bat using the current console code page, so UTF-8 vs GBK
REM behaves differently across machines. All Chinese text is printed by Python.

setlocal
cd /d "%~dp0"
set "PY=%~dp0.venv\Scripts\python.exe"

if not exist "%PY%" (
    echo [ERROR] venv not found: "%PY%"
    echo Create it with:  python -m venv .venv
    echo Then install:    .venv\Scripts\python.exe -m pip install -r requirements.txt
    exit /b 1
)

set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1

if "%~1"=="" goto usage
if /i "%~1"=="check"     goto check
if /i "%~1"=="gate"      goto gate
if /i "%~1"=="selfcheck" goto gate
if /i "%~1"=="verify"    goto verify
goto run

:check
"%PY%" check-code.py
exit /b %ERRORLEVEL%

:gate
"%PY%" check-code.py
exit /b %ERRORLEVEL%

:verify
"%PY%" -m verify_batch1
exit /b %ERRORLEVEL%

:run
"%PY%" %*
exit /b %ERRORLEVEL%

:usage
echo Usage:
echo   run.bat check      - full gate (syntax + self-check + gate self-check)
echo   run.bat verify     - batch 1 verification only
echo   run.bat selfcheck  - prove the gate can actually fail
echo   run.bat main.py    - run any script under this folder
exit /b 0
