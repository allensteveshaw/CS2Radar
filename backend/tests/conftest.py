# -*- coding: utf-8 -*-
"""Worker H fixtures: isolated tmp data dirs, no side effects on other tests."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from cs2radar import config
from cs2radar.app import create_app
from cs2radar.clock import FixedClock


@pytest.fixture(autouse=True)
def isolate_ai_credentials(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.setattr("cs2radar.ai_key.saved_credential", lambda: None)


def _isolate_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, demo: bool) -> Path:
    data_dir = tmp_path / "data"
    backup_dir = tmp_path / "backups"
    data_dir.mkdir(parents=True, exist_ok=True)
    backup_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("CS2RADAR_DATA_DIR", str(data_dir))
    monkeypatch.delenv("STEAMDT_API_KEY", raising=False)
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.setattr("cs2radar.ai_key.saved_credential", lambda: None)
    monkeypatch.delenv("CS2RADAR_DB", raising=False)
    monkeypatch.delenv("CS2RADAR_PORT", raising=False)
    monkeypatch.delenv("CS2RADAR_AI_MODEL", raising=False)
    if demo:
        monkeypatch.setenv("CS2RADAR_DEMO", "1")
    else:
        monkeypatch.delenv("CS2RADAR_DEMO", raising=False)
    # DATA_DIR / BACKUP_DIR are computed at import time.
    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    monkeypatch.setattr(config, "BACKUP_DIR", backup_dir)
    return data_dir


class _AppClientFactory:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        self.tmp_path = tmp_path
        self.monkeypatch = monkeypatch
        self._stack: list[tuple[TestClient, object]] = []

    def __call__(self, *, demo: bool = False, fixed_now: str = "2026-12-19T10:00:00Z"):
        _isolate_config(self.tmp_path, self.monkeypatch, demo=demo)
        settings = config.Settings.default()
        clock = FixedClock(fixed_now)
        app = create_app(settings, clock=clock, run_loop=False)
        client_cm = TestClient(app, base_url="http://127.0.0.1:8765")
        client = client_cm.__enter__()
        self._stack.append((client_cm, app.state.service))
        return client, app.state.service

    def close(self) -> None:
        while self._stack:
            client_cm, svc = self._stack.pop()
            try:
                client_cm.__exit__(None, None, None)
            finally:
                try:
                    svc.db.close()
                except Exception:
                    pass


@pytest.fixture
def make_app_client(tmp_path, monkeypatch):
    factory = _AppClientFactory(tmp_path, monkeypatch)
    try:
        yield factory
    finally:
        factory.close()


@pytest.fixture
def demo_client(make_app_client):
    client, _svc = make_app_client(demo=True)
    return client


@pytest.fixture
def prod_client(make_app_client):
    client, _svc = make_app_client(demo=False)
    return client
