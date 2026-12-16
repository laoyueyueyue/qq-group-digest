from __future__ import annotations

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Optional

from app import __version__ as LOCAL_VERSION

BASE_DIR = Path(__file__).resolve().parent
HOST = "127.0.0.1"
PORT = 8000
URL = f"http://{HOST}:{PORT}"
LLBOT_WEBUI_PORT = 3080

_NETSTAT_LISTEN_STATES = {"LISTENING", "LISTEN", "侦听"}


def is_port_open(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def wait_port_closed(host: str, port: int, timeout: float = 8.0) -> bool:
    deadline = time.monotonic() + max(0.5, float(timeout))
    while time.monotonic() < deadline:
        if not is_port_open(host, port):
            return True
        time.sleep(0.25)
    return not is_port_open(host, port)


def get_running_server_version(url: str = URL, timeout: float = 1.5) -> Optional[str]:
    """
    通过 /openapi.json 识别当前监听端口是否属于本助手，并返回其运行版本号。
    若无法访问、解析失败或并非本助手服务，返回 None（避免误判其他占用 8000 端口的程序）。
    """
    openapi_url = f"{url.rstrip('/')}/openapi.json"
    req = urllib.request.Request(openapi_url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="ignore")
        payload = json.loads(raw)
    except Exception:
        return None

    if not isinstance(payload, dict):
        return None
    info = payload.get("info")
    paths = payload.get("paths")
    if not isinstance(info, dict):
        return None

    title = str(info.get("title") or "")
    has_signature = (
        "QQ" in title
        or "群聊" in title
        or (isinstance(paths, dict) and "/api/dashboard" in paths)
    )
    if not has_signature:
        return None

    version = str(info.get("version") or "").strip()
    return version or None


def parse_listening_pid_from_netstat(netstat_output: str, port: int) -> Optional[int]:
    """从 Windows `netstat -ano` 输出中精确解析监听指定端口的 PID。"""
    target_suffix = f":{int(port)}"
    for raw_line in (netstat_output or "").splitlines():
        parts = raw_line.split()
        if len(parts) < 5:
            continue
        proto = parts[0].upper()
        if proto != "TCP":
            continue
        local_addr = parts[1]
        state = parts[3].upper()
        pid_str = parts[4]
        if not local_addr.endswith(target_suffix):
            continue
        # 避免 :8000 误匹配其他后缀，要求端口前必须是 :
        if state not in _NETSTAT_LISTEN_STATES:
            continue
        if pid_str.isdigit():
            pid = int(pid_str)
            if pid > 0:
                return pid
    return None


def find_listening_pid(port: int = PORT) -> Optional[int]:
    """查询本机正在监听指定 TCP 端口的进程 PID。"""
    try:
        out = subprocess.check_output(
            ["netstat", "-ano", "-p", "TCP"],
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="gbk",
            errors="ignore",
        )
        return parse_listening_pid_from_netstat(out, port)
    except Exception:
        return None


def is_python_pid(pid: int) -> bool:
    """二次确认目标 PID 属于 Python 进程，防止误杀其他系统或第三方应用。"""
    if pid <= 0 or pid == os.getpid():
        return False
    try:
        out = subprocess.check_output(
            ["tasklist", "/FI", f"PID eq {int(pid)}", "/FO", "CSV", "/NH"],
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="gbk",
            errors="ignore",
        )
        first_line = next((ln.strip() for ln in out.splitlines() if ln.strip()), "")
        if not first_line:
            return False
        m = re.match(r'^"([^"]+)"', first_line)
        image_name = (m.group(1) if m else first_line).lower()
        return "python" in image_name
    except Exception:
        return False


def terminate_pid(pid: int) -> bool:
    """安全终止旧版 Python 后端进程（不影响独立运行的 LuckyLilliaBot）。"""
    if not is_python_pid(pid):
        return False
    try:
        res = subprocess.run(
            ["taskkill", "/PID", str(int(pid)), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        return res.returncode == 0
    except Exception:
        return False


def handle_existing_server(
    *,
    local_version: str = LOCAL_VERSION,
    url: str = URL,
    host: str = HOST,
    port: int = PORT,
    auto_restart: bool = True,
) -> str:
    """
    当目标端口已有服务监听时，检查其版本并决定动作：
    - 'reuse'   : 同版本本助手运行中，直接打开浏览器复用
    - 'restart' : 检测到旧版本（或版本不一致）并已安全停止旧进程，调用方应启动新服务
    - 'abort'   : 端口被非本助手程序占用，或未能安全停止旧进程，需人工处理
    """
    running_version = get_running_server_version(url)
    if running_version is None:
        print(f"[警告] 端口 {port} 已被其他程序占用（或现有服务未响应 /openapi.json），无法自动接管。")
        print(f"[提示] 请先关闭占用 {host}:{port} 的程序后再重试。")
        return "abort"

    if running_version == local_version:
        print(f"[提示] 总结助手 v{running_version} 已在 {url} 运行中，直接为你打开网页...")
        return "reuse"

    print(
        f"[升级] 检测到后台运行的是旧版本 v{running_version}，当前代码已更新为 v{local_version}！"
    )
    if not auto_restart:
        print("[提示] 当前已禁用自动重启（--no-auto-restart），请先手动关闭旧窗口再重新启动。")
        return "abort"

    pid = find_listening_pid(port)
    if not pid:
        print(f"[警告] 未能定位监听端口 {port} 的旧进程 PID，请先手动关闭旧的启动窗口后再重试。")
        return "abort"

    print(f"[升级] 正在安全停止旧版本后端进程 (PID={pid})，不会影响 LuckyLilliaBot...")
    if not terminate_pid(pid):
        print(f"[警告] 无法自动停止旧进程 (PID={pid})，请手动关闭旧窗口或以管理员权限重试。")
        return "abort"

    if not wait_port_closed(host, port, timeout=8.0):
        print(f"[警告] 等待端口 {port} 释放超时，请手动检查后台进程后重试。")
        return "abort"

    print(f"[升级] 旧版本 v{running_version} 已停止，即将拉起新版本 v{local_version}...")
    return "restart"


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
    parser.add_argument(
        "--no-auto-restart",
        action="store_true",
        help="Do not automatically restart an outdated running backend instance",
    )
    args = parser.parse_args()

    print("==================================================")
    print(f"  QQ 群聊智能总结助手 v{LOCAL_VERSION} (Magpie · DeepSeek)")
    print("==================================================")

    if is_port_open(HOST, PORT):
        action = handle_existing_server(
            local_version=LOCAL_VERSION,
            url=URL,
            host=HOST,
            port=PORT,
            auto_restart=not args.no_auto_restart,
        )
        if action == "reuse":
            webbrowser.open(URL)
            if args.with_llbot:
                launch_llbot_if_needed()
            time.sleep(2)
            return 0
        if action == "abort":
            time.sleep(3)
            return 1
        # action == "restart": 旧版本已安全停止，继续往下启动新版本

    threading.Thread(target=delayed_open_and_link, args=(args.with_llbot,), daemon=True).start()

    print(f"[启动] 正在启动本地服务 {URL} (v{LOCAL_VERSION}) ...")
    print("[提示] 保持此窗口开启即可持续静默收集群消息；按 Ctrl+C 可停止服务。")

    import uvicorn

    uvicorn.run("app.main:app", host=HOST, port=PORT, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
