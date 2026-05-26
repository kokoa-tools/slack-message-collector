from __future__ import annotations

import sqlite3
from pathlib import Path
from unittest.mock import MagicMock, patch

from typer.testing import CliRunner

from slack_collector import db
from slack_collector.cli import app

runner = CliRunner()


CHANNEL_ID = "C01TESTAAAA"


def _seed_smoke_repo(tmp_path: Path) -> Path:
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        "data_dir: " + str(tmp_path / "data") + "\n"
        "download_files: false\n"
        "lookback_days: 30\n"
        "rate_limit_sleep_sec: 0.0\n"
        "max_retry_count: 1\n"
        "channels:\n"
        f"  - {CHANNEL_ID}\n"
        "refresh_workspace: false\n"
        "refresh_users: true\n"
        "fetch_all_workspace_users: false\n",
        encoding="utf-8",
    )
    return cfg_path


def _build_mock_client(active_users: list[str]) -> MagicMock:
    client = MagicMock()
    client.conversations_info.return_value = {
        "channel": {"id": CHANNEL_ID, "name": "general", "is_member": True}
    }
    client.conversations_history.return_value = {
        "ok": True,
        "messages": [{"ts": f"1700.00{i}", "user": uid, "text": "x"} for i, uid in enumerate(active_users, 1)],
        "has_more": False,
        "response_metadata": {"next_cursor": ""},
    }
    client.conversations_replies.return_value = {
        "ok": True, "messages": [], "has_more": False, "response_metadata": {"next_cursor": ""},
    }
    client.users_info.side_effect = lambda user: {
        "user": {"id": user, "name": f"user-{user.lower()}", "profile": {"display_name": f"d-{user}"}}
    }
    return client


def test_sync_does_not_call_users_list_by_default(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-test")
    cfg_path = _seed_smoke_repo(tmp_path)
    client = _build_mock_client(["UA", "UB"])

    with patch("slack_collector.cli.build_client", return_value=client):
        result = runner.invoke(app, ["sync", "-c", str(cfg_path)])
    assert result.exit_code == 0, result.output

    assert not client.users_list.called
    assert client.users_info.called
    fetched = {call.kwargs.get("user") or call.args[0] for call in client.users_info.call_args_list}
    assert fetched == {"UA", "UB"}

    db_conn = sqlite3.connect(tmp_path / "data" / "slack.db")
    db_conn.row_factory = sqlite3.Row
    user_rows = {r["id"] for r in db_conn.execute("SELECT id FROM users")}
    assert user_rows == {"UA", "UB"}


def test_sync_with_fetch_all_calls_users_list(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-test")
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        "data_dir: " + str(tmp_path / "data") + "\n"
        "download_files: false\n"
        "rate_limit_sleep_sec: 0.0\n"
        f"channels: [{CHANNEL_ID}]\n"
        "refresh_workspace: false\n"
        "refresh_users: false\n"
        "fetch_all_workspace_users: true\n",
        encoding="utf-8",
    )

    client = _build_mock_client(["UA"])
    client.users_list.return_value = {
        "ok": True,
        "members": [
            {"id": "U_ALL_1", "name": "alice"},
            {"id": "U_ALL_2", "name": "bob"},
        ],
        "response_metadata": {"next_cursor": ""},
    }

    with patch("slack_collector.cli.build_client", return_value=client):
        result = runner.invoke(app, ["sync", "-c", str(cfg_path)])
    assert result.exit_code == 0, result.output

    assert client.users_list.called

    db_conn = sqlite3.connect(tmp_path / "data" / "slack.db")
    db_conn.row_factory = sqlite3.Row
    user_rows = {r["id"] for r in db_conn.execute("SELECT id FROM users")}
    assert {"U_ALL_1", "U_ALL_2"}.issubset(user_rows)


def test_users_sync_default_skips_users_list(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-test")
    cfg_path = _seed_smoke_repo(tmp_path)

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    conn = db.open_db(data_dir / "slack.db")
    db.init_schema(conn)
    db.upsert_channel(conn, {"id": CHANNEL_ID, "name": "general"})
    db.write_message(conn, CHANNEL_ID, {"ts": "1700.001", "user": "U_NEW"})
    conn.commit()
    conn.close()

    client = MagicMock()
    client.users_info.return_value = {"user": {"id": "U_NEW", "name": "newbie"}}

    with patch("slack_collector.cli.build_client", return_value=client):
        result = runner.invoke(app, ["users-sync", "-c", str(cfg_path)])
    assert result.exit_code == 0, result.output
    assert not client.users_list.called
    assert client.users_info.called


def test_users_sync_all_calls_users_list(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-test")
    cfg_path = _seed_smoke_repo(tmp_path)

    client = MagicMock()
    client.users_list.return_value = {
        "ok": True,
        "members": [{"id": "U_X", "name": "x"}],
        "response_metadata": {"next_cursor": ""},
    }

    with patch("slack_collector.cli.build_client", return_value=client):
        result = runner.invoke(app, ["users-sync", "--all", "-c", str(cfg_path)])
    assert result.exit_code == 0, result.output
    assert client.users_list.called
