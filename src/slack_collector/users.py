from __future__ import annotations

import logging
import sqlite3
import time

from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

from . import db
from .client import paginate

log = logging.getLogger(__name__)


def refresh_all_users(conn: sqlite3.Connection, client: WebClient, sleep_sec: float = 0.5) -> int:
    count = 0
    for user in paginate(client.users_list, key="members", limit=200):
        db.upsert_user(conn, user)
        count += 1
        if count % 200 == 0:
            conn.commit()
            time.sleep(sleep_sec)
    conn.commit()
    log.info("Refreshed %d users", count)
    return count


def resolve_unknown_users(conn: sqlite3.Connection, client: WebClient, sleep_sec: float = 0.5) -> int:
    unknown = db.unknown_user_ids_in_messages(conn)
    if not unknown:
        return 0
    fetched = 0
    for uid in unknown:
        try:
            resp = client.users_info(user=uid)
        except SlackApiError as e:
            log.warning("users.info failed for %s: %s", uid, e.response.get("error"))
            continue
        user = resp.get("user")
        if user:
            db.upsert_user(conn, user)
            fetched += 1
        time.sleep(sleep_sec)
    conn.commit()
    log.info("Resolved %d previously-unknown users", fetched)
    return fetched
