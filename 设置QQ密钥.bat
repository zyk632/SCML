@echo off
cd /d "%~dp0"

echo ============================================================
echo   Set QQ Bot AppSecret (hidden input)
echo ============================================================
echo.
echo   Paste the AppSecret from https://q.qq.com
echo   It will NOT be displayed, and will NOT be sent anywhere.
echo   It is written to .env only (git-ignored).
echo.

.venv\Scripts\python.exe tools\set_qq_secret.py

echo.
pause
