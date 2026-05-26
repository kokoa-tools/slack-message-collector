from __future__ import annotations

import logging
import sqlite3
import time
from dataclasses import dataclass

from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

from . import db
from .config import Config

log = logging.getLogger(__name__)


@dataclass
class SyncStats:
    messages_added: int = 0
    messages_updated: int = 0
    threads_processed: int = 0
    reactions_added: int = 0
    files_seen: int = 0
    files_downloaded: int = 0
    oldest_ts: str | None = None
    latest_ts: str | None = None

    def as_dict(self) -> dict:
        return {
            "messages_added": self.messages_added,
            "messages_updated": self.messages_updated,
            "threads_processed": self.threads_processed,
            "reactions_added": self.reactions_added,
            "files_seen": self.files_seen,
            "files_downloaded": self.files_downloaded,
        }


def list_channels(client: WebClient, *, types: str = "public_channel,private_channel") -> list[dict]:
    out: list[dict] = []
    cursor = None
    while True:
        resp = client.conversations_list(
            types=types,
            exclude_archived=False,
            limit=200,
            cursor=cursor,
        )
        out.extend(resp.get("channels") or [])
        cursor = (resp.get("response_metadata") or {}).get("next_cursor")
        if not cursor:
            break
    return out


def resolve_channel(client: WebClient, conn: sqlite3.Connection, identifier: str) -> dict | None:
    if identifier.startswith(("C", "G", "D")) and len(identifier) >= 9 and identifier.isalnum():
        try:
            resp = client.conversations_info(channel=identifier)
            return resp.get("channel")
        except SlackApiError as e:
            log.error("conversations.info failed for %s: %s", identifier, e.response.get("error"))
            return None
    row = conn.execute("SELECT raw_json FROM channels WHERE name=?", (identifier,)).fetchone()
    if row is not None:
        import json
        return json.loads(row["raw_json"])
    for ch in list_channels(client):
        if ch.get("name") == identifier:
            return ch
    return None


def fetch_workspace(conn: sqlite3.Connection, client: WebClient) -> None:
    try:
        resp = client.team_info()
    except SlackApiError as e:
        log.warning("team.info failed: %s", e.response.get("error"))
        return
    team = resp.get("team")
    if team:
        db.upsert_workspace(conn, team)
        conn.commit()


def sync_channel(
    conn: sqlite3.Connection,
    client: WebClient,
    channel: dict,
    cfg: Config,
) -> SyncStats:
    channel_id = channel["id"]
    db.upsert_channel(conn, channel)
    conn.commit()

    state = db.get_sync_state(conn, channel_id)
    is_full = state is None or state["last_ts"] is None
    mode = "full" if is_full else "incremental"
    last_ts = state["last_ts"] if state is not None else None

    log.info(
        "Sync %s (id=%s) mode=%s last_ts=%s",
        channel.get("name") or channel_id, channel_id, mode, last_ts,
    )

    run_id = db.start_run(conn, channel_id, mode)
    conn.commit()
    stats = SyncStats()
    try:
        _sync_history(conn, client, channel_id, last_ts, cfg, stats)
        _sync_threads(conn, client, channel_id, cfg, stats)
        db.upsert_sync_state(conn, channel_id, last_ts=stats.latest_ts, full_sync=is_full)
        conn.commit()
        db.finish_run(
            conn, run_id, status="success", stats=stats.as_dict(),
            oldest_ts=stats.oldest_ts, latest_ts=stats.latest_ts,
        )
        conn.commit()
        log.info(
            "Sync %s done: +%d msgs, ~%d updated, %d threads, %d reactions, %d files",
            channel.get("name") or channel_id,
            stats.messages_added, stats.messages_updated,
            stats.threads_processed, stats.reactions_added, stats.files_seen,
        )
    except Exception as e:
        conn.commit()
        db.finish_run(conn, run_id, status="failed", error=str(e), stats=stats.as_dict())
        conn.commit()
        raise
    return stats


def _sync_history(
    conn: sqlite3.Connection,
    client: WebClient,
    channel_id: str,
    last_ts: str | None,
    cfg: Config,
    stats: SyncStats,
) -> None:
    cursor: str | None = None
    while True:
        params = {
            "channel": channel_id,
            "limit": 200,
            "include_all_metadata": True,
            "inclusive": False,
        }
        if last_ts:
            params["oldest"] = last_ts
        if cursor:
            params["cursor"] = cursor

        resp = client.conversations_history(**params)
        messages = resp.get("messages") or []
        for m in messages:
            _store_message(conn, channel_id, m, stats)
        conn.commit()

        if not resp.get("has_more"):
            break
        cursor = (resp.get("response_metadata") or {}).get("next_cursor")
        if not cursor:
            break
        time.sleep(cfg.rate_limit_sleep_sec)


def _sync_threads(
    conn: sqlite3.Connection,
    client: WebClient,
    channel_id: str,
    cfg: Config,
    stats: SyncStats,
) -> None:
    threads = db.active_threads(conn, channel_id, cfg.lookback_days)
    for row in threads:
        parent_ts = row["ts"]
        cursor: str | None = None
        while True:
            params = {
                "channel": channel_id,
                "ts": parent_ts,
                "limit": 200,
                "include_all_metadata": True,
            }
            if cursor:
                params["cursor"] = cursor
            try:
                resp = client.conversations_replies(**params)
            except SlackApiError as e:
                err = e.response.get("error")
                log.warning("conversations.replies failed for %s/%s: %s", channel_id, parent_ts, err)
                break

            for m in resp.get("messages") or []:
                _store_message(conn, channel_id, m, stats)
            conn.commit()

            if not resp.get("has_more"):
                break
            cursor = (resp.get("response_metadata") or {}).get("next_cursor")
            if not cursor:
                break
            time.sleep(cfg.rate_limit_sleep_sec)
        stats.threads_processed += 1
        time.sleep(cfg.rate_limit_sleep_sec)


def _store_message(
    conn: sqlite3.Connection,
    channel_id: str,
    message: dict,
    stats: SyncStats,
) -> None:
    result = db.write_message(conn, channel_id, message)
    if result == "inserted":
        stats.messages_added += 1
    elif result == "updated":
        stats.messages_updated += 1

    ts = message["ts"]
    stats.latest_ts = _max_ts(stats.latest_ts, ts)
    stats.oldest_ts = _min_ts(stats.oldest_ts, ts)

    reactions = message.get("reactions") or []
    if reactions:
        added = db.replace_reactions(conn, channel_id, ts, reactions)
        stats.reactions_added += added

    for f in message.get("files") or []:
        if not isinstance(f, dict) or not f.get("id"):
            continue
        db.upsert_file(conn, channel_id, ts, f)
        stats.files_seen += 1


def _max_ts(a: str | None, b: str | None) -> str | None:
    if a is None:
        return b
    if b is None:
        return a
    return a if float(a) >= float(b) else b


def _min_ts(a: str | None, b: str | None) -> str | None:
    if a is None:
        return b
    if b is None:
        return a
    return a if float(a) <= float(b) else b
