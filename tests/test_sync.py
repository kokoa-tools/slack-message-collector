from __future__ import annotations

import sqlite3
from unittest.mock import MagicMock

from slack_collector import db, sync
from slack_collector.config import Config


def _hist(messages: list[dict], has_more: bool = False, next_cursor: str = "") -> dict:
    return {
        "ok": True,
        "messages": messages,
        "has_more": has_more,
        "response_metadata": {"next_cursor": next_cursor},
    }


def _reply(messages: list[dict], has_more: bool = False, next_cursor: str = "") -> dict:
    return _hist(messages, has_more=has_more, next_cursor=next_cursor)


def test_phase1_full_sync_paginates(conn: sqlite3.Connection, cfg: Config) -> None:
    client = MagicMock()
    page1 = _hist(
        [{"ts": "1700.001", "user": "U1", "text": "a"},
         {"ts": "1700.002", "user": "U1", "text": "b"}],
        has_more=True, next_cursor="next1",
    )
    page2 = _hist(
        [{"ts": "1700.003", "user": "U2", "text": "c"}],
        has_more=False,
    )
    client.conversations_history.side_effect = [page1, page2]

    channel = {"id": "C001", "name": "general"}
    stats = sync.sync_channel(conn, client, channel, cfg)

    assert stats.messages_added == 3
    assert client.conversations_history.call_count == 2
    first_call = client.conversations_history.call_args_list[0].kwargs
    assert "oldest" not in first_call
    assert first_call["channel"] == "C001"
    assert first_call["inclusive"] is False

    second_call = client.conversations_history.call_args_list[1].kwargs
    assert second_call["cursor"] == "next1"


def test_phase1_incremental_passes_oldest(conn: sqlite3.Connection, cfg: Config) -> None:
    db.upsert_sync_state(conn, "C001", last_ts="1700.005", full_sync=True)
    conn.commit()

    client = MagicMock()
    client.conversations_history.return_value = _hist(
        [{"ts": "1700.010", "user": "U1", "text": "x"}]
    )
    channel = {"id": "C001", "name": "general"}
    stats = sync.sync_channel(conn, client, channel, cfg)

    assert client.conversations_history.call_args.kwargs["oldest"] == "1700.005"
    assert client.conversations_history.call_args.kwargs["inclusive"] is False
    assert stats.messages_added == 1

    state = db.get_sync_state(conn, "C001")
    assert state["last_ts"] == "1700.010"


def test_phase2_fetches_replies_for_active_threads(conn: sqlite3.Connection, cfg: Config) -> None:
    import time
    client = MagicMock()
    base = time.time() - 86400
    parent_ts = f"{base:.6f}"
    reply1_ts = f"{base + 60:.6f}"
    reply2_ts = f"{base + 120:.6f}"
    history = _hist([{
        "ts": parent_ts, "thread_ts": parent_ts, "user": "U1", "text": "parent",
        "reply_count": 2, "latest_reply": reply2_ts,
    }])
    client.conversations_history.return_value = history
    client.conversations_replies.return_value = _reply([
        {"ts": parent_ts, "thread_ts": parent_ts, "user": "U1", "text": "parent",
         "reply_count": 2, "latest_reply": reply2_ts},
        {"ts": reply1_ts, "thread_ts": parent_ts, "user": "U2", "text": "r1"},
        {"ts": reply2_ts, "thread_ts": parent_ts, "user": "U3", "text": "r2"},
    ])

    channel = {"id": "C001", "name": "general"}
    stats = sync.sync_channel(conn, client, channel, cfg)

    assert client.conversations_replies.called
    call = client.conversations_replies.call_args.kwargs
    assert call["channel"] == "C001"
    assert call["ts"] == parent_ts
    assert stats.threads_processed == 1

    row = conn.execute(
        "SELECT COUNT(*) AS c FROM messages WHERE channel_id='C001'"
    ).fetchone()
    assert row["c"] == 3


def test_idempotent_rerun_adds_zero(conn: sqlite3.Connection, cfg: Config) -> None:
    client = MagicMock()
    client.conversations_history.return_value = _hist(
        [{"ts": "1700.030", "user": "U1", "text": "once"}]
    )
    channel = {"id": "C001", "name": "general"}
    sync.sync_channel(conn, client, channel, cfg)

    client.conversations_history.reset_mock()
    client.conversations_history.return_value = _hist([])
    stats2 = sync.sync_channel(conn, client, channel, cfg)

    assert stats2.messages_added == 0
    assert stats2.messages_updated == 0


def test_reactions_and_files_captured(conn: sqlite3.Connection, cfg: Config) -> None:
    client = MagicMock()
    msg = {
        "ts": "1700.040", "user": "U1", "text": "hi",
        "reactions": [{"name": "tada", "users": ["U2", "U3"]}],
        "files": [{"id": "F1", "name": "img.png", "url_private": "https://x/1", "size": 123}],
    }
    client.conversations_history.return_value = _hist([msg])
    channel = {"id": "C001", "name": "general"}
    stats = sync.sync_channel(conn, client, channel, cfg)

    assert stats.reactions_added == 2
    assert stats.files_seen == 1
    rows = conn.execute("SELECT name, user_id FROM reactions ORDER BY user_id").fetchall()
    assert [(r["name"], r["user_id"]) for r in rows] == [("tada", "U2"), ("tada", "U3")]
    f = conn.execute("SELECT id, name FROM files").fetchone()
    assert f["id"] == "F1"
    assert f["name"] == "img.png"


def test_sync_run_recorded_in_collection_runs(conn: sqlite3.Connection, cfg: Config) -> None:
    client = MagicMock()
    client.conversations_history.return_value = _hist(
        [{"ts": "1700.050", "user": "U1", "text": "x"}]
    )
    channel = {"id": "C001", "name": "general"}
    sync.sync_channel(conn, client, channel, cfg)

    runs = db.recent_runs(conn)
    assert len(runs) == 1
    assert runs[0]["status"] == "success"
    assert runs[0]["mode"] == "full"
    assert runs[0]["messages_added"] == 1
