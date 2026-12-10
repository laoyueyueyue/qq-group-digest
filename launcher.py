from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
HOST = "127.0.0.1"
PORT = 8000
URL = f"http://{HOST}:{PORT}"


def is_port_open(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def is_process_running(exe_name: str) -> bool:
    try:
        out = subprocess.check_output(
            ["tasklist", "/FI", f"IMAGENAME eq {exe_name}"],
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="gbk",
            errors="ignore",
        )
        return exe_name.lower() in out.lower()
    except Exception:
        return False


def find_llbot_exe() -> Path | None:
    custom = os.environ.get("LLBOT_DIR", "").strip()
    candidates = []
    if custom:
        candidates.append(Path(custom) / "LuckyLillia.exe")
    candidates.append(BASE_DIR.parent / "LuckyLilliaBot" / "LuckyLillia.exe")
    for p in candidates:
        if p.exists():
            return p.resolve()
    return None


LLBOT_WEBUI_PORT = 3080


def is_llbot_running() -> bool:
    """只要 LLBot 的 WebUI 端口(3080)已监听，或桌面外壳进程在运行，即判定已启动。"""
    if is_port_open("127.0.0.1", LLBOT_WEBUI_PORT):
        return True
    return is_process_running("LuckyLillia.exe")


def launch_llbot_if_needed() -> None:
    exe = find_llbot_exe()
    if not exe:
        print("[提示] 未在同级目录找到 LuckyLilliaBot\\LuckyLillia.exe，跳过联动启动。")
        return
    if is_llbot_running():
        print("[提示] 检测到 LuckyLillia / LLBot (端口 3080) 已在后台运行，跳过重复启动。")
        return
    print(f"[联动] 正在启动 LuckyLillia: {exe}")
    subprocess.Popen(
        [str(exe)],
        cwd=str(exe.parent),
        creationflags=getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        close_fds=True,
    )


def delayed_open_and_link(with_llbot: bool) -> None:
    # 等待 8000 端口监听就绪（最多等 15 秒）
    for _ in range(30):
        if is_port_open(HOST, PORT):
            break
        time.sleep(0.5)
    print(f"[浏览器] 正在打开控制台: {URL}")
    webbrowser.open(URL)
    if with_llbot:
        time.sleep(0.5)
        launch_llbot_if_needed()


def main() -> int:
    parser = argparse.ArgumentParser(description="QQ Group Digest Launcher")
    parser.add_argument("--with-llbot", action="store_true", help="Also launch LuckyLillia.exe if not running")
    args = parser.parse_args()

    print("==================================================")
    print("  QQ 群聊智能总结助手 (Magpie · DeepSeek)")
    print("==================================================")

    if is_port_open(HOST, PORT):
        print(f"[提示] 总结助手已在 {URL} 运行中，直接为你打开网页...")
        webbrowser.open(URL)
        if args.with_llbot:
            launch_llbot_if_needed()
        time.sleep(2)
        return 0

    threading.Thread(target=delayed_open_and_link, args=(args.with_llbot,), daemon=True).start()

    print(f"[启动] 正在启动本地服务 {URL} ...")
    print("[提示] 保持此窗口开启即可持续静默收集群消息；按 Ctrl+C 可停止服务。")

    import uvicorn

    uvicorn.run("app.main:app", host=HOST, port=PORT, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
