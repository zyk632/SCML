@echo off
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [!] 没找到 .venv，先在项目目录建好虚拟环境。
    pause
    exit /b 1
)

echo.
echo 正在启动管理台，浏览器会自动打开 http://127.0.0.1:8790/
echo 关闭这个窗口 = 停止管理台；也可以按 Ctrl+C。
echo.

".venv\Scripts\python.exe" -m api.server %*
pause
