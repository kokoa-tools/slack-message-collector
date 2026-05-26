from __future__ import annotations

import sqlite3
from pathlib import Path
from unittest.mock import MagicMock, patch

from slack_collector import db, files
from slack_collector.config import Config


def _enable_downloads(cfg: Config) -> Config:
    cfg.download_files = True
    return cfg


def _seed_pending_file(conn: sqlite3.Connection, file_id: str, name: str = "x.bin") -> None:
    db.write_message(conn, "C001", {"ts": "1700.001", "user": "U1"})
    db.upsert_file(conn, "C001", "1700.001", {
        "id": file_id, "name": name,
        "url_private": f"https://files.slack.com/{file_id}",
        "url_private_download": f"https://files.slack.com/{file_id}/download",
    })
    conn.commit()


def _mock_response(status_code: int = 200, content: bytes = b"hello", content_type: str = "image/png") -> MagicMock:
    response = MagicMock()
    response.status_code = status_code
    response.headers = {"content-type": content_type}
    response.iter_content = lambda chunk_size: [content]
    response.__enter__ = lambda self: response
    response.__exit__ = lambda *a: None
    return response


def test_download_writes_file_and_marks_downloaded(
    conn: sqlite3.Connection, cfg: Config, tmp_data_dir: Path
) -> None:
    _enable_downloads(cfg)
    _seed_pending_file(conn, "F1")

    with patch("slack_collector.files.requests.Session") as SessionCls:
        session = MagicMock()
        SessionCls.return_value.__enter__.return_value = session
        session.get.return_value = _mock_response(content=b"hello-bytes")
        n = files.download_pending(conn, cfg, token="xoxb-x")
    assert n == 1

    row = conn.execute("SELECT downloaded, local_path, download_error FROM files WHERE id='F1'").fetchone()
    assert row["downloaded"] == 1
    assert row["download_error"] is None
    assert row["local_path"] is not None
    out_file = tmp_data_dir / row["local_path"]
    assert out_file.exists()
    assert out_file.read_bytes() == b"hello-bytes"


def test_download_marks_error_on_http_failure(conn: sqlite3.Connection, cfg: Config) -> None:
    _enable_downloads(cfg)
    _seed_pending_file(conn, "F2")

    with patch("slack_collector.files.requests.Session") as SessionCls:
        session = MagicMock()
        SessionCls.return_value.__enter__.return_value = session
        session.get.return_value = _mock_response(status_code=401)
        n = files.download_pending(conn, cfg, token="xoxb-x")
    assert n == 0

    row = conn.execute("SELECT downloaded, download_error FROM files WHERE id='F2'").fetchone()
    assert row["downloaded"] == 0
    assert "HTTP 401" in (row["download_error"] or "")


def test_download_skipped_when_disabled(conn: sqlite3.Connection, cfg: Config) -> None:
    cfg.download_files = False
    _seed_pending_file(conn, "F3")

    with patch("slack_collector.files.requests.Session") as SessionCls:
        n = files.download_pending(conn, cfg, token="xoxb-x")
        SessionCls.assert_not_called()
    assert n == 0


def test_retry_clears_errors(conn: sqlite3.Connection, cfg: Config) -> None:
    _seed_pending_file(conn, "F4")
    db.mark_file_error(conn, "F4", "previous fail")
    conn.commit()

    cleared = db.clear_file_errors(conn)
    conn.commit()
    assert cleared == 1
    assert db.failed_files(conn) == []
    assert [r["id"] for r in db.pending_files(conn)] == ["F4"]
