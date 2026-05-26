from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from dotenv import load_dotenv


@dataclass
class Config:
    data_dir: Path
    download_files: bool = True
    lookback_days: int = 30
    rate_limit_sleep_sec: float = 1.0
    max_retry_count: int = 10
    channels: list[str] = field(default_factory=list)
    refresh_workspace: bool = True
    refresh_users: bool = True
    fetch_all_workspace_users: bool = False
    config_path: Path | None = None

    @property
    def db_path(self) -> Path:
        return self.data_dir / "slack.db"

    @property
    def files_dir(self) -> Path:
        return self.data_dir / "files"


def load_config(config_path: Path | None = None) -> Config:
    load_dotenv()
    path = _resolve_config_path(config_path)
    raw: dict = {}
    if path is not None and path.exists():
        with path.open("r", encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}

    data_dir = Path(raw.get("data_dir", "./data")).expanduser().resolve()
    cfg = Config(
        data_dir=data_dir,
        download_files=bool(raw.get("download_files", True)),
        lookback_days=int(raw.get("lookback_days", 30)),
        rate_limit_sleep_sec=float(raw.get("rate_limit_sleep_sec", 1.0)),
        max_retry_count=int(raw.get("max_retry_count", 10)),
        channels=[str(c) for c in (raw.get("channels") or [])],
        refresh_workspace=bool(raw.get("refresh_workspace", True)),
        refresh_users=bool(raw.get("refresh_users", True)),
        fetch_all_workspace_users=bool(raw.get("fetch_all_workspace_users", False)),
        config_path=path,
    )
    return cfg


def _resolve_config_path(explicit: Path | None) -> Path | None:
    if explicit is not None:
        return explicit.expanduser().resolve()
    candidates = [Path("config.yaml"), Path("config.yml")]
    for candidate in candidates:
        if candidate.exists():
            return candidate.resolve()
    return None


def require_bot_token() -> str:
    token = os.environ.get("SLACK_BOT_TOKEN")
    if not token:
        raise RuntimeError(
            "SLACK_BOT_TOKEN is not set. Put it in your .env file or export it in your shell."
        )
    return token
