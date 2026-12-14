"""Shared test fixtures for KB-Curator."""

import os

import pytest
from sqlalchemy.ext.asyncio import create_async_engine


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture(autouse=True)
async def _init_test_db(monkeypatch, tmp_path):
    """每个用例独占内存数据库，不读取或清理应用数据库。"""
    from kb_curator.core import config
    from kb_curator.services import db, vector_store

    monkeypatch.chdir(tmp_path)
    for key in tuple(os.environ):
        if key.startswith("KB_CURATOR_"):
            monkeypatch.delenv(key)
    monkeypatch.setattr(config, "_settings", None)
    monkeypatch.setattr(vector_store, "_stores", {})
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    monkeypatch.setattr(db, "_engine", engine)
    monkeypatch.setattr(db, "_session_factory", None)
    try:
        await db.init_db()
        yield
    finally:
        await engine.dispose()
