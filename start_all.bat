@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ==================================================
echo   QQ 群聊智能总结助手 · 一键启动 (后端 + LLBot)
echo ==================================================

rem 默认自动探测同级目录的 LuckyLilliaBot，也可通过环境变量 LLBOT_DIR 自定义路径
if not defined LLBOT_DIR (
    for %%I in ("%~dp0..\LuckyLilliaBot") do set "LLBOT_DIR=%%~fI"
)
set "LLBOT_EXE=%LLBOT_DIR%\LuckyLillia.exe"

if not exist ".venv\Scripts\python.exe" (
    echo [初始化] 首次运行，正在创建 Python 虚拟环境并安装依赖...
    python -m venv .venv
    if errorlevel 1 (
        echo 创建虚拟环境失败，请确认已安装 Python 3.10+。
        pause
        exit /b 1
    )
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
)

rem 1) 检查总结助手 (8000端口) 是否已在运行
netstat -ano | findstr ":8000 " | findstr "LISTENING" >nul 2>&1
if not errorlevel 1 (
    echo [提示] 总结助手已在运行中，直接为你打开网页...
    start "" "http://127.0.0.1:8000"
    goto :check_llbot_only
)

rem 2) 先启动总结助手，后台静默延迟 2 秒自动打开网页并按需启动 LuckyLillia（避免反向 WS 抢跑）
if exist "%LLBOT_EXE%" (
    tasklist /FI "IMAGENAME eq LuckyLillia.exe" 2>nul | find /I "LuckyLillia.exe" >nul
    if errorlevel 1 (
        echo [联动] 2 秒后将自动打开控制台网页并启动 LuckyLillia...
        start "" /min powershell -NoProfile -WindowStyle Hidden -Command "Start-Sleep -Seconds 2; Start-Process 'http://127.0.0.1:8000'; Start-Process -FilePath $env:LLBOT_EXE -WorkingDirectory $env:LLBOT_DIR"
    ) else (
        echo [提示] LuckyLillia 已在运行中，2 秒后打开控制台网页...
        start "" /min powershell -NoProfile -WindowStyle Hidden -Command "Start-Sleep -Seconds 2; Start-Process 'http://127.0.0.1:8000'"
    )
) else (
    echo [提示] 未在 %LLBOT_DIR% 找到 LuckyLillia.exe，仅启动总结助手...
    start "" /min powershell -NoProfile -WindowStyle Hidden -Command "Start-Sleep -Seconds 2; Start-Process 'http://127.0.0.1:8000'"
)

echo [启动] 正在启动本地总结助手服务 http://127.0.0.1:8000 ...
echo 提示：保持此窗口开启即可持续静默收集群消息；按 Ctrl+C 可停止后端。
".venv\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 8000
pause
exit /b 0

:check_llbot_only
if exist "%LLBOT_EXE%" (
    tasklist /FI "IMAGENAME eq LuckyLillia.exe" 2>nul | find /I "LuckyLillia.exe" >nul
    if errorlevel 1 (
        echo [联动] 正在启动 LuckyLillia...
        start "" /D "%LLBOT_DIR%" "%LLBOT_EXE%"
    ) else (
        echo [提示] LuckyLillia 也已在运行中，无需重复启动。
    )
)
timeout /t 2 /nobreak >nul
exit /b 0
