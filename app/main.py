from __future__ import annotations

import logging

from app.factory import create_app

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)

# 保持 `uvicorn app.main:app` 启动方式 100% 兼容
app = create_app()
