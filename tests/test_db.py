from __future__ import annotations

import sqlite3

from slack_collector import db


def test_schema_creates_all_tables(conn: sqlite3.Connection) -> None:
    tables = {
        row["name"]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    expected = {
        "workspace", "channels", "users", "messages", "reactions",
        "files", "sync_state", "collection_runs", "schema_meta",
    }
    assert expected.issubset(tables)


def test_schema_version_recorded(conn: sqlite3.Connection) -> None:
    row = conn.execute("SELECT value FROM schema_meta WHERE key='version'").fetchone()
    assert row["value"] == "1"


def test_write_message_inserts_and_dedupes(conn: sqlite3.Connection) -> None:
    msg = {"ts": "1700000000.000100", "user": "U1", "type": "message", "text": "hi"}
    assert db.write_message(conn, "C001", msg) == "inserted"
    assert db.write_message(conn, "C001", msg) == "skipped"
    rows = conn.execute("SELECT COUNT(*) AS c FROM messages").fetchone()
    assert rows["c"] == 1


def test_write_message_detects_edit(conn: sqlite3.Connection) -> None:
    msg = {"ts": "1700000000.000100", "user": "U1", "text": "v1"}
    assert db.write_message(conn, "C001", msg) == "inserted"
    edited = dict(msg)
    edited["text"] = "v2"
    edited["edited"] = {"user": "U1", "ts": "1700000050.000000"}
    assert db.write_message(conn, "C001", edited) == "updated"
    row = conn.execute("SELECT text, edited_ts FROM messages WHERE ts=?", (msg["ts"],)).fetchone()
    assert row["text"] == "v2"
    assert row["edited_ts"] == "1700000050.000000"


def test_thread_parent_flagging(conn: sqlite3.Connection) -> None:
    parent = {"ts": "1700000000.000200", "thread_ts": "1700000000.000200", "reply_count": 3, "latest_reply": "1700001000.0", "user": "U1"}
    db.write_message(conn, "C001", parent)
    row = conn.execute("SELECT is_thread_parent, is_reply FROM messages WHERE ts=?", (parent["ts"],)).fetchone()
    assert row["is_thread_parent"] == 1
    assert row["is_reply"] == 0

    reply = {"ts": "1700000500.000000", "thread_ts": "1700000000.000200", "user": "U2", "text": "yo"}
    db.write_message(conn, "C001", reply)
    row = conn.execute("SELECT is_thread_parent, is_reply FROM messages WHERE ts=?", (reply["ts"],)).fetchone()
    assert row["is_thread_parent"] == 0
    assert row["is_reply"] == 1


def test_reactions_replaced(conn: sqlite3.Connection) -> None:
    msg = {"ts": "1700000000.000300", "user": "U1"}
    db.write_message(conn, "C001", msg)
    reactions = [{"name": "thumbsup", "users": ["U2", "U3"]}, {"name": "tada", "users": ["U4"]}]
    n = db.replace_reactions(conn, "C001", msg["ts"], reactions)
    assert n == 3
    rows = conn.execute("SELECT COUNT(*) AS c FROM reactions WHERE message_ts=?", (msg["ts"],)).fetchone()
    assert rows["c"] == 3

    reactions2 = [{"name": "thumbsup", "users": ["U2"]}]
    db.replace_reactions(conn, "C001", msg["ts"], reactions2)
    rows = conn.execute("SELECT COUNT(*) AS c FROM reactions WHERE message_ts=?", (msg["ts"],)).fetchone()
    assert rows["c"] == 1


def test_sync_state_tracks_max_ts(conn: sqlite3.Connection) -> None:
    db.upsert_sync_state(conn, "C001", last_ts="1700000000.000100", full_sync=True)
    db.upsert_sync_state(conn, "C001", last_ts="1700000050.000100", full_sync=False)
    state = db.get_sync_state(conn, "C001")
    assert state["last_ts"] == "1700000050.000100"
    assert state["last_full_sync_at"] is not None
    assert state["last_incremental_at"] is not None

    db.upsert_sync_state(conn, "C001", last_ts="1699999999.000000", full_sync=False)
    state = db.get_sync_state(conn, "C001")
    assert state["last_ts"] == "1700000050.000100"


def test_pending_files_excludes_downloaded_and_errored(conn: sqlite3.Connection) -> None:
    db.write_message(conn, "C001", {"ts": "1700000000.000400"})
    db.upsert_file(conn, "C001", "1700000000.000400", {"id": "F1", "name": "a.png", "url_private": "https://x/1"})
    db.upsert_file(conn, "C001", "1700000000.000400", {"id": "F2", "name": "b.png", "url_private": "https://x/2"})
    db.upsert_file(conn, "C001", "1700000000.000400", {"id": "F3", "name": "c.png", "url_private": "https://x/3"})
    db.mark_file_downloaded(conn, "F2", "files/C001/F2/b.png")
    db.mark_file_error(conn, "F3", "boom")
    pending = db.pending_files(conn)
    assert [r["id"] for r in pending] == ["F1"]


def test_active_threads_respects_lookback(conn: sqlite3.Connection) -> None:
    import time
    now = time.time()
    old_ts = f"{now - 86400 * 365:.6f}"
    new_ts = f"{now - 86400 * 5:.6f}"
    db.write_message(conn, "C001", {
        "ts": old_ts, "thread_ts": old_ts, "reply_count": 2, "latest_reply": old_ts, "user": "U1",
    })
    db.write_message(conn, "C001", {
        "ts": new_ts, "thread_ts": new_ts, "reply_count": 2, "latest_reply": new_ts, "user": "U1",
    })
    threads = db.active_threads(conn, "C001", lookback_days=30)
    ts_seen = [t["ts"] for t in threads]
    assert new_ts in ts_seen
    assert old_ts not in ts_seen


def test_unknown_user_ids_covers_message_parent_editor_and_reactions(conn: sqlite3.Connection) -> None:
    db.upsert_user(conn, {"id": "U_KNOWN", "name": "known"})

    db.write_message(conn, "C001", {"ts": "1700.001", "user": "U_AUTHOR"})
    db.write_message(conn, "C001", {
        "ts": "1700.002", "user": "U_AUTHOR",
        "thread_ts": "1700.002", "reply_count": 1, "latest_reply": "1700.003",
        "parent_user_id": "U_PARENT",
    })
    db.write_message(conn, "C001", {
        "ts": "1700.004", "user": "U_AUTHOR2",
        "edited": {"ts": "1700.005", "user": "U_EDITOR"},
    })
    db.write_message(conn, "C001", {"ts": "1700.006", "user": "U_KNOWN"})
    db.replace_reactions(conn, "C001", "1700.001", [
        {"name": "tada", "users": ["U_REACTOR", "U_KNOWN"]},
    ])

    unknown = set(db.unknown_user_ids_in_messages(conn))
    assert "U_AUTHOR" in unknown
    assert "U_AUTHOR2" in unknown
    assert "U_PARENT" in unknown
    assert "U_EDITOR" in unknown
    assert "U_REACTOR" in unknown
    assert "U_KNOWN" not in unknown


def test_run_lifecycle(conn: sqlite3.Connection) -> None:
    run_id = db.start_run(conn, "C001", "incremental")
    db.finish_run(
        conn, run_id, status="success",
        stats={"messages_added": 5, "messages_updated": 1, "threads_processed": 2,
               "reactions_added": 3, "files_seen": 0, "files_downloaded": 0},
        oldest_ts="1700000000.0", latest_ts="1700000050.0",
    )
    runs = db.recent_runs(conn, limit=10)
    assert len(runs) == 1
    assert runs[0]["status"] == "success"
    assert runs[0]["messages_added"] == 5
