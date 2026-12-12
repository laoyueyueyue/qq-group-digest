from __future__ import annotations

from fastapi import Request

from app.container import AppContainer


def get_container(request: Request) -> AppContainer:
    """从 FastAPI app.state 获取依赖注入容器。"""
    return request.app.state.container
