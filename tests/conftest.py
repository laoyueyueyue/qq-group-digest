from __future__ import annotations

from pathlib import Path
from typing import Iterator, Tuple

import pytest
from fastapi.testclient import TestClient

from app.container import AppContainer
from app.factory import create_app


@pytest.fixture()
def isolated_container(tmp_path: Path) -> Iterator[AppContainer]:
    """每个测试独享独立临时目录（配置、SQLite、归档、缓存、头像 100% 与真实 data/ 物理隔离）。"""
    container = AppContainer.from_root(tmp_path)
    try:
        yield container
    finally:
        container.db.close()


@pytest.fixture()
def api_env(isolated_container: AppContainer) -> Iterator[Tuple[TestClient, AppContainer]]:
    app = create_app(container=isolated_container)
    with TestClient(app) as client:
        yield client, isolated_container
