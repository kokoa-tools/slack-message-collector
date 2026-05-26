from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

import requests

from . import db
from .config import Config
from .util import ensure_dir, safe_filename

log = logging.getLogger(__name__)


def download_pending(
    conn: sqlite3.Connection,
    cfg: Config,
    token: str,
    *,
    max_per_run: int | None = None,
) -> int:
    if not cfg.download_files:
        log.info("download_files=false; skipping file downloads")
        return 0

    rows = db.pending_files(conn)
    if not rows:
        return 0

    files_root = ensure_dir(cfg.files_dir)
    downloaded = 0
    with requests.Session() as session:
        session.headers.update({"Authorization": f"Bearer {token}"})
        for row in rows:
            if max_per_run is not None and downloaded >= max_per_run:
                break
            file_id = row["id"]
            url = row["url_private_download"] or row["url_private"]
            if not url:
                db.mark_file_error(conn, file_id, "no url_private")
                conn.commit()
                continue
            target = _target_path(files_root, row)
            try:
                _download_to(session, url, target)
                rel = target.relative_to(cfg.data_dir)
                db.mark_file_downloaded(conn, file_id, str(rel))
                downloaded += 1
            except Exception as e:
                db.mark_file_error(conn, file_id, f"{type(e).__name__}: {e}")
                log.warning("file %s download failed: %s", file_id, e)
            finally:
                conn.commit()
    return downloaded


def _target_path(root: Path, row: sqlite3.Row) -> Path:
    channel_id = row["channel_id"] or "_unknown"
    file_id = row["id"]
    name = safe_filename(row["name"], fallback=f"{file_id}.bin")
    target_dir = ensure_dir(root / channel_id / file_id)
    return target_dir / name


def _download_to(session: requests.Session, url: str, target: Path) -> None:
    with session.get(url, stream=True, timeout=60, allow_redirects=True) as r:
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code}")
        ctype = r.headers.get("content-type", "")
        if ctype.startswith("text/html"):
            raise RuntimeError("got HTML (auth likely failed or file revoked)")
        with target.open("wb") as out:
            for chunk in r.iter_content(chunk_size=64 * 1024):
                if chunk:
                    out.write(chunk)
