from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from slack_collector import db
from slack_collector.config import Config


@pytest.fixture()
def tmp_data_dir(tmp_path: Path) -> Path:
    return tmp_path


@pytest.fixture()
def cfg(tmp_data_dir: Path) -> Config:
    return Config(
        data_dir=tmp_data_dir,
        download_files=False,
        lookback_days=30,
        rate_limit_sleep_sec=0.0,
        max_retry_count=1,
        channels=[],
    )


@pytest.fixture()
def conn(cfg: Config) -> sqlite3.Connection:
    c = db.open_db(cfg.db_path)
    db.init_schema(c)
    db.upsert_channel(c, {"id": "C001", "name": "general"})
    c.commit()
    return c
