from __future__ import annotations

import io
import json

import launcher


class _FakeUrlResp:
    def __init__(self, payload: dict):
        self._raw = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self._raw


def test_parse_listening_pid_from_netstat():
    sample_en = """
Active Connections

  Proto  Local Address          Foreign Address        State           PID
  TCP    0.0.0.0:135            0.0.0.0:0              LISTENING       1024
  TCP    127.0.0.1:80001        0.0.0.0:0              LISTENING       9999
  TCP    127.0.0.1:8000         0.0.0.0:0              LISTENING       49860
  TCP    127.0.0.1:8000         127.0.0.1:54321        ESTABLISHED     49860
"""
    assert launcher.parse_listening_pid_from_netstat(sample_en, 8000) == 49860
    assert launcher.parse_listening_pid_from_netstat(sample_en, 8001) is None

    sample_zh = """
  TCP    127.0.0.1:8000         0.0.0.0:0              侦听            51234
"""
    assert launcher.parse_listening_pid_from_netstat(sample_zh, 8000) == 51234


def test_get_running_server_version_validates_signature(monkeypatch):
    monkeypatch.setattr(
        launcher.urllib.request,
        "urlopen",
        lambda req, timeout=1.5: _FakeUrlResp(
            {"info": {"title": "QQ 群聊智能总结助手", "version": "2.2.0"}, "paths": {"/api/dashboard": {}}}
        ),
    )
    assert launcher.get_running_server_version("http://127.0.0.1:8000") == "2.2.0"

    # 非本助手服务（防误杀）
    monkeypatch.setattr(
        launcher.urllib.request,
        "urlopen",
        lambda req, timeout=1.5: _FakeUrlResp({"info": {"title": "Other App", "version": "1.0.0"}, "paths": {}}),
    )
    assert launcher.get_running_server_version("http://127.0.0.1:8000") is None


def test_handle_existing_server_reuse_restart_and_abort(monkeypatch):
    # 1) 同版本 -> 直接复用
    monkeypatch.setattr(launcher, "get_running_server_version", lambda url: "2.3.0")
    assert launcher.handle_existing_server(local_version="2.3.0") == "reuse"

    # 2) 旧版本 -> 定位并停止旧进程，等待端口释放，返回 restart
    monkeypatch.setattr(launcher, "get_running_server_version", lambda url: "2.2.0")
    monkeypatch.setattr(launcher, "find_listening_pid", lambda port: 49860)
    killed = []
    monkeypatch.setattr(launcher, "terminate_pid", lambda pid: (killed.append(pid) or True))
    monkeypatch.setattr(launcher, "wait_port_closed", lambda host, port, timeout=8.0: True)
    assert launcher.handle_existing_server(local_version="2.3.0") == "restart"
    assert killed == [49860]

    # 3) 禁用自动重启 -> 返回 abort 且不杀进程
    killed.clear()
    assert launcher.handle_existing_server(local_version="2.3.0", auto_restart=False) == "abort"
    assert killed == []

    # 4) 非本助手占用端口 -> 返回 abort 且绝不误杀
    monkeypatch.setattr(launcher, "get_running_server_version", lambda url: None)
    assert launcher.handle_existing_server(local_version="2.3.0") == "abort"
    assert killed == []


def test_meta_endpoint_exposes_app_version(api_env):
    client, _ = api_env
    res = client.get("/api/meta")
    assert res.status_code == 200
    assert res.json()["app_version"] == launcher.LOCAL_VERSION
