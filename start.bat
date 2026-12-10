@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ==================================================
echo      QQ 群聊智能总结助手 (Magpie · DeepSeek)
echo ==================================================

if not exist ".venv\Scripts\python.exe" (
    echo [1/3] 首次运行，正在创建 Python 虚拟环境...
    python -m venv .venv
    if errorlevel 1 (
        echo 创建虚拟环境失败，请确认已安装 Python 3.10+。
        pause
        exit /b 1
    )
    echo [2/3] 正在安装依赖包...
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
)

echo [启动] 正在启动本地服务 http://127.0.0.1:8000 ...
echo 提示：保持此窗口开启即可持续收集群消息；按 Ctrl+C 可停止运行。

start "" cmd /c "timeout /t 2 /nobreak >nul && start http://127.0.0.1:8000"
".venv\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 8000

pause
