from __future__ import annotations

from fastapi import APIRouter, Depends, WebSocket
from fastapi.responses import HTMLResponse

from app.api.deps import get_container
from app.container import AppContainer

router = APIRouter()


@router.get("/", response_class=HTMLResponse)
async def index_page(container: AppContainer = Depends(get_container)):
    dist_html = container.paths.static_dir / "dist" / "index.html"
    if not dist_html.exists():
        return HTMLResponse(
            "<h1>Web 前端尚未构建，请先在 frontend/ 目录执行 npm run build</h1>",
            status_code=503,
        )
    return HTMLResponse(
        dist_html.read_text(encoding="utf-8"),
        headers={"Cache-Control": "no-cache"},
    )


@router.websocket("/onebot/v11/ws")
@router.websocket("/ws/onebot")
async def onebot_reverse_ws(websocket: WebSocket):
    container: AppContainer = websocket.app.state.container
    await container.onebot_hub.handle_reverse_ws(websocket)
