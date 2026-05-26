from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from importlib import resources
from pathlib import Path
from typing import Any

from .util import now_iso


def open_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    schema_sql = resources.files("slack_collector").joinpath("schema.sql").read_text(encoding="utf-8")
    conn.executescript(schema_sql)
    conn.commit()


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def upsert_workspace(conn: sqlite3.Connection, team: dict) -> None:
    conn.execute(
        """
        INSERT INTO workspace (team_id, name, domain, raw_json, updated_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(team_id) DO UPDATE SET
          name=excluded.name,
          domain=excluded.domain,
          raw_json=excluded.raw_json,
          updated_at=excluded.updated_at
        """,
        (team["id"], team.get("name"), team.get("domain"), json.dumps(team), now_iso()),
    )


def upsert_channel(conn: sqlite3.Connection, channel: dict) -> None:
    conn.execute(
        """
        INSERT INTO channels (id, name, is_private, is_archived, is_member, created, topic, purpose, raw_json, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
          name=excluded.name,
          is_private=excluded.is_private,
          is_archived=excluded.is_archived,
          is_member=excluded.is_member,
          created=excluded.created,
          topic=excluded.topic,
          purpose=excluded.purpose,
          raw_json=excluded.raw_json,
          updated_at=excluded.updated_at
        """,
        (
            channel["id"],
            channel.get("name"),
            int(bool(channel.get("is_private"))),
            int(bool(channel.get("is_archived"))),
            int(bool(channel.get("is_member"))),
            channel.get("created"),
            (channel.get("topic") or {}).get("value"),
            (channel.get("purpose") or {}).get("value"),
            json.dumps(channel),
            now_iso(),
        ),
    )


def upsert_user(conn: sqlite3.Connection, user: dict) -> None:
    profile = user.get("profile") or {}
    conn.execute(
        """
        INSERT INTO users (id, name, real_name, display_name, email, is_bot, is_app_user, deleted, tz, raw_json, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
          name=excluded.name,
          real_name=excluded.real_name,
          display_name=excluded.display_name,
          email=excluded.email,
          is_bot=excluded.is_bot,
          is_app_user=excluded.is_app_user,
          deleted=excluded.deleted,
          tz=excluded.tz,
          raw_json=excluded.raw_json,
          updated_at=excluded.updated_at
        """,
        (
            user["id"],
            user.get("name"),
            user.get("real_name") or profile.get("real_name"),
            profile.get("display_name"),
            profile.get("email"),
            int(bool(user.get("is_bot"))),
            int(bool(user.get("is_app_user"))),
            int(bool(user.get("deleted"))),
            user.get("tz"),
            json.dumps(user),
            now_iso(),
        ),
    )


def known_user_ids(conn: sqlite3.Connection) -> set[str]:
    return {row["id"] for row in conn.execute("SELECT id FROM users")}


def unknown_user_ids_in_messages(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        """
        SELECT DISTINCT uid FROM (
          SELECT user_id        AS uid FROM messages  WHERE user_id        IS NOT NULL
          UNION
          SELECT parent_user_id AS uid FROM messages  WHERE parent_user_id IS NOT NULL
          UNION
          SELECT edited_user    AS uid FROM messages  WHERE edited_user    IS NOT NULL
          UNION
          SELECT user_id        AS uid FROM reactions WHERE user_id        IS NOT NULL
        ) AS seen
        WHERE uid NOT IN (SELECT id FROM users)
        """
    ).fetchall()
    return [r["uid"] for r in rows]


def write_message(conn: sqlite3.Connection, channel_id: str, message: dict) -> str:
    ts = message["ts"]
    thread_ts = message.get("thread_ts")
    is_reply = 1 if (thread_ts is not None and thread_ts != ts) else 0
    is_thread_parent = 1 if (thread_ts == ts and (message.get("reply_count") or 0) > 0) else 0
    edited = message.get("edited") or {}

    existing = conn.execute(
        "SELECT edited_ts, reply_count, latest_reply FROM messages WHERE channel_id=? AND ts=?",
        (channel_id, ts),
    ).fetchone()

    payload = (
        channel_id,
        ts,
        thread_ts,
        message.get("parent_user_id"),
        message.get("user"),
        message.get("bot_id"),
        message.get("app_id"),
        message.get("type"),
        message.get("subtype"),
        message.get("text"),
        message.get("reply_count"),
        message.get("reply_users_count"),
        message.get("latest_reply"),
        is_thread_parent,
        is_reply,
        edited.get("ts"),
        edited.get("user"),
        json.dumps(message),
        now_iso(),
    )

    if existing is None:
        conn.execute(
            """
            INSERT INTO messages (channel_id, ts, thread_ts, parent_user_id, user_id, bot_id, app_id,
                                  type, subtype, text, reply_count, reply_users_count, latest_reply,
                                  is_thread_parent, is_reply, edited_ts, edited_user, raw_json, fetched_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            payload,
        )
        return "inserted"

    new_edit = edited.get("ts")
    old_edit = existing["edited_ts"]
    new_replies = message.get("reply_count") or 0
    old_replies = existing["reply_count"] or 0
    new_latest = message.get("latest_reply")
    old_latest = existing["latest_reply"]

    changed = (
        (new_edit is not None and new_edit != old_edit)
        or (new_replies != old_replies)
        or (new_latest != old_latest)
    )
    if not changed:
        return "skipped"

    conn.execute(
        """
        UPDATE messages SET
          thread_ts=?, parent_user_id=?, user_id=?, bot_id=?, app_id=?,
          type=?, subtype=?, text=?,
          reply_count=?, reply_users_count=?, latest_reply=?,
          is_thread_parent=?, is_reply=?, edited_ts=?, edited_user=?,
          raw_json=?, fetched_at=?
        WHERE channel_id=? AND ts=?
        """,
        (
            thread_ts,
            message.get("parent_user_id"),
            message.get("user"),
            message.get("bot_id"),
            message.get("app_id"),
            message.get("type"),
            message.get("subtype"),
            message.get("text"),
            message.get("reply_count"),
            message.get("reply_users_count"),
            message.get("latest_reply"),
            is_thread_parent,
            is_reply,
            edited.get("ts"),
            edited.get("user"),
            json.dumps(message),
            now_iso(),
            channel_id,
            ts,
        ),
    )
    return "updated"


def replace_reactions(conn: sqlite3.Connection, channel_id: str, message_ts: str, reactions: Iterable[dict]) -> int:
    conn.execute(
        "DELETE FROM reactions WHERE channel_id=? AND message_ts=?",
        (channel_id, message_ts),
    )
    rows = []
    fetched = now_iso()
    for r in reactions:
        name = r.get("name")
        if not name:
            continue
        for uid in r.get("users") or []:
            rows.append((channel_id, message_ts, name, uid, fetched))
    if rows:
        conn.executemany(
            """
            INSERT OR IGNORE INTO reactions (channel_id, message_ts, name, user_id, fetched_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            rows,
        )
    return len(rows)


def upsert_file(conn: sqlite3.Connection, channel_id: str, message_ts: str, f: dict) -> None:
    conn.execute(
        """
        INSERT INTO files (id, channel_id, message_ts, name, title, mimetype, filetype, size,
                           url_private, url_private_download, permalink, raw_json, fetched_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
          name=excluded.name,
          title=excluded.title,
          mimetype=excluded.mimetype,
          filetype=excluded.filetype,
          size=excluded.size,
          url_private=excluded.url_private,
          url_private_download=excluded.url_private_download,
          permalink=excluded.permalink,
          raw_json=excluded.raw_json,
          fetched_at=excluded.fetched_at
        """,
        (
            f["id"],
            channel_id,
            message_ts,
            f.get("name"),
            f.get("title"),
            f.get("mimetype"),
            f.get("filetype"),
            f.get("size"),
            f.get("url_private"),
            f.get("url_private_download"),
            f.get("permalink"),
            json.dumps(f),
            now_iso(),
        ),
    )


def get_sync_state(conn: sqlite3.Connection, channel_id: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM sync_state WHERE channel_id=?", (channel_id,)
    ).fetchone()


def upsert_sync_state(
    conn: sqlite3.Connection,
    channel_id: str,
    *,
    last_ts: str | None = None,
    full_sync: bool = False,
) -> None:
    now = now_iso()
    existing = get_sync_state(conn, channel_id)
    if existing is None:
        conn.execute(
            """
            INSERT INTO sync_state (channel_id, last_ts, last_full_sync_at, last_incremental_at)
            VALUES (?, ?, ?, ?)
            """,
            (channel_id, last_ts, now if full_sync else None, now if not full_sync else None),
        )
        return
    new_last = _max_ts(existing["last_ts"], last_ts)
    full_at = now if full_sync else existing["last_full_sync_at"]
    incr_at = now if not full_sync else existing["last_incremental_at"]
    conn.execute(
        """
        UPDATE sync_state SET last_ts=?, last_full_sync_at=?, last_incremental_at=?
        WHERE channel_id=?
        """,
        (new_last, full_at, incr_at, channel_id),
    )


def _max_ts(a: str | None, b: str | None) -> str | None:
    if a is None:
        return b
    if b is None:
        return a
    return a if float(a) >= float(b) else b


def active_threads(conn: sqlite3.Connection, channel_id: str, lookback_days: int) -> list[sqlite3.Row]:
    cutoff_epoch = _epoch_n_days_ago(lookback_days)
    return conn.execute(
        """
        SELECT ts, latest_reply, reply_count FROM messages
        WHERE channel_id=? AND is_thread_parent=1
          AND CAST(IFNULL(latest_reply, ts) AS REAL) >= ?
        ORDER BY CAST(ts AS REAL) ASC
        """,
        (channel_id, cutoff_epoch),
    ).fetchall()


def _epoch_n_days_ago(days: int) -> float:
    import time
    return time.time() - days * 86400


def pending_files(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT * FROM files
        WHERE downloaded=0 AND download_error IS NULL
        ORDER BY rowid ASC
        """
    ).fetchall()


def failed_files(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM files WHERE downloaded=0 AND download_error IS NOT NULL"
    ).fetchall()


def clear_file_errors(conn: sqlite3.Connection) -> int:
    cur = conn.execute("UPDATE files SET download_error=NULL WHERE downloaded=0")
    return cur.rowcount


def mark_file_downloaded(conn: sqlite3.Connection, file_id: str, local_path: str) -> None:
    conn.execute(
        "UPDATE files SET downloaded=1, local_path=?, download_error=NULL WHERE id=?",
        (local_path, file_id),
    )


def mark_file_error(conn: sqlite3.Connection, file_id: str, error: str) -> None:
    conn.execute(
        "UPDATE files SET download_error=? WHERE id=?",
        (error, file_id),
    )


def start_run(conn: sqlite3.Connection, channel_id: str, mode: str) -> int:
    cur = conn.execute(
        """
        INSERT INTO collection_runs (channel_id, mode, started_at, status)
        VALUES (?, ?, ?, 'running')
        """,
        (channel_id, mode, now_iso()),
    )
    return int(cur.lastrowid)


def finish_run(
    conn: sqlite3.Connection,
    run_id: int,
    *,
    status: str,
    error: str | None = None,
    stats: dict[str, Any] | None = None,
    oldest_ts: str | None = None,
    latest_ts: str | None = None,
) -> None:
    stats = stats or {}
    conn.execute(
        """
        UPDATE collection_runs SET
          finished_at=?, status=?, error=?,
          oldest_ts=?, latest_ts=?,
          messages_added=?, messages_updated=?,
          threads_processed=?, reactions_added=?,
          files_seen=?, files_downloaded=?
        WHERE id=?
        """,
        (
            now_iso(),
            status,
            error,
            oldest_ts,
            latest_ts,
            int(stats.get("messages_added", 0)),
            int(stats.get("messages_updated", 0)),
            int(stats.get("threads_processed", 0)),
            int(stats.get("reactions_added", 0)),
            int(stats.get("files_seen", 0)),
            int(stats.get("files_downloaded", 0)),
            run_id,
        ),
    )


def status_summary(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT c.id, c.name, c.is_private, c.is_archived,
               s.last_ts, s.last_full_sync_at, s.last_incremental_at,
               (SELECT COUNT(*) FROM messages m WHERE m.channel_id=c.id) AS message_count
        FROM channels c
        LEFT JOIN sync_state s ON s.channel_id = c.id
        ORDER BY c.name
        """
    ).fetchall()


def recent_runs(conn: sqlite3.Connection, limit: int = 20) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT r.*, c.name AS channel_name FROM collection_runs r
        LEFT JOIN channels c ON c.id = r.channel_id
        ORDER BY r.id DESC LIMIT ?
        """,
        (limit,),
    ).fetchall()
