from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from . import db, files, sync, users
from .client import build_client
from .config import Config, load_config, require_bot_token
from .util import configure_logging, ensure_dir

app = typer.Typer(add_completion=False, help="Slack channel data collector.")
console = Console()


def _bootstrap(config_path: Path | None, verbose: bool) -> tuple[Config, sqlite3.Connection]:
    configure_logging(verbose=verbose)
    cfg = load_config(config_path)
    ensure_dir(cfg.data_dir)
    conn = db.open_db(cfg.db_path)
    db.init_schema(conn)
    return cfg, conn


@app.command()
def init(
    config_path: Path | None = typer.Option(None, "--config", "-c"),
) -> None:
    cfg, conn = _bootstrap(config_path, verbose=False)
    console.print(f"[green]Initialized[/green] data dir: {cfg.data_dir}")
    console.print(f"DB: {cfg.db_path}")
    console.print(f"Files dir: {cfg.files_dir}")
    console.print()
    console.print("[bold]Required Bot Token scopes:[/bold]")
    for scope in [
        "channels:history", "groups:history",
        "channels:read", "groups:read",
        "users:read", "users.profile:read",
        "files:read", "reactions:read", "team:read",
    ]:
        console.print(f"  - {scope}")
    console.print()
    if not cfg.config_path:
        console.print("[yellow]No config.yaml found.[/yellow] Copy config.example.yaml to config.yaml and edit.")
    if not Path(".env").exists():
        console.print("[yellow]No .env found.[/yellow] Copy .env.example to .env and add your SLACK_BOT_TOKEN.")


channels_app = typer.Typer(help="Inspect and manage tracked channels.")
app.add_typer(channels_app, name="channels")


@channels_app.command("list")
def channels_list(
    config_path: Path | None = typer.Option(None, "--config", "-c"),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    cfg, conn = _bootstrap(config_path, verbose)
    token = require_bot_token()
    client = build_client(token, max_retry_count=cfg.max_retry_count)
    chans = sync.list_channels(client)
    for ch in chans:
        db.upsert_channel(conn, ch)
    conn.commit()
    table = Table(title="Channels visible to the bot")
    table.add_column("ID")
    table.add_column("Name")
    table.add_column("Private", justify="center")
    table.add_column("Member", justify="center")
    table.add_column("Archived", justify="center")
    for ch in sorted(chans, key=lambda c: c.get("name") or ""):
        table.add_row(
            ch.get("id", ""),
            ch.get("name", ""),
            "yes" if ch.get("is_private") else "no",
            "yes" if ch.get("is_member") else "no",
            "yes" if ch.get("is_archived") else "no",
        )
    console.print(table)


@channels_app.command("tracked")
def channels_tracked(
    config_path: Path | None = typer.Option(None, "--config", "-c"),
) -> None:
    cfg, conn = _bootstrap(config_path, verbose=False)
    rows = db.status_summary(conn)
    table = Table(title="Tracked channels")
    table.add_column("ID")
    table.add_column("Name")
    table.add_column("Messages", justify="right")
    table.add_column("Last ts")
    table.add_column("Last full")
    table.add_column("Last incr")
    for r in rows:
        table.add_row(
            r["id"] or "",
            r["name"] or "",
            str(r["message_count"]),
            r["last_ts"] or "-",
            r["last_full_sync_at"] or "-",
            r["last_incremental_at"] or "-",
        )
    console.print(table)
    if cfg.channels:
        console.print()
        console.print(f"[dim]config.yaml channels: {', '.join(cfg.channels)}[/dim]")


@app.command("sync", help="Run a sync over tracked channels.")
def sync_cmd(
    channel: str | None = typer.Option(None, "--channel", help="Channel ID or name (overrides config list)"),
    full: bool = typer.Option(False, "--full", help="Force full re-fetch (clears last_ts)"),
    config_path: Path | None = typer.Option(None, "--config", "-c"),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    cfg, conn = _bootstrap(config_path, verbose)
    token = require_bot_token()
    client = build_client(token, max_retry_count=cfg.max_retry_count)

    if cfg.refresh_workspace:
        sync.fetch_workspace(conn, client)
    if cfg.fetch_all_workspace_users:
        users.refresh_all_users(conn, client, sleep_sec=cfg.rate_limit_sleep_sec)

    identifiers = [channel] if channel else cfg.channels
    if not identifiers:
        console.print("[red]No channels configured.[/red] Edit config.yaml or pass --channel.")
        raise typer.Exit(code=1)

    for ident in identifiers:
        ch = sync.resolve_channel(client, conn, ident)
        if ch is None:
            console.print(f"[red]Could not resolve channel: {ident}[/red]")
            continue
        if full:
            conn.execute("UPDATE sync_state SET last_ts=NULL WHERE channel_id=?", (ch["id"],))
            conn.commit()
        try:
            sync.sync_channel(conn, client, ch, cfg)
        except Exception as e:
            console.print(f"[red]sync failed for {ident}: {e}[/red]")
            continue

    if cfg.refresh_users:
        users.resolve_unknown_users(conn, client, sleep_sec=cfg.rate_limit_sleep_sec)

    if cfg.download_files:
        downloaded = files.download_pending(conn, cfg, token)
        console.print(f"Downloaded {downloaded} new files")


@app.command()
def status(
    config_path: Path | None = typer.Option(None, "--config", "-c"),
    runs: int = typer.Option(10, "--runs", help="How many recent runs to show"),
) -> None:
    cfg, conn = _bootstrap(config_path, verbose=False)
    rows = db.status_summary(conn)
    table = Table(title="Channels")
    table.add_column("ID")
    table.add_column("Name")
    table.add_column("Messages", justify="right")
    table.add_column("Last ts")
    table.add_column("Last incr")
    for r in rows:
        table.add_row(
            r["id"] or "",
            r["name"] or "",
            str(r["message_count"]),
            r["last_ts"] or "-",
            r["last_incremental_at"] or "-",
        )
    console.print(table)

    run_rows = db.recent_runs(conn, limit=runs)
    rtable = Table(title=f"Recent {runs} runs")
    rtable.add_column("ID", justify="right")
    rtable.add_column("Channel")
    rtable.add_column("Mode")
    rtable.add_column("Status")
    rtable.add_column("+msg", justify="right")
    rtable.add_column("~msg", justify="right")
    rtable.add_column("Threads", justify="right")
    rtable.add_column("Files", justify="right")
    rtable.add_column("Started")
    rtable.add_column("Finished")
    for r in run_rows:
        rtable.add_row(
            str(r["id"]),
            r["channel_name"] or r["channel_id"],
            r["mode"],
            r["status"],
            str(r["messages_added"]),
            str(r["messages_updated"]),
            str(r["threads_processed"]),
            str(r["files_seen"]),
            r["started_at"] or "-",
            r["finished_at"] or "-",
        )
    console.print(rtable)


files_app = typer.Typer(help="File download operations.")
app.add_typer(files_app, name="files")


@files_app.command("retry")
def files_retry(
    config_path: Path | None = typer.Option(None, "--config", "-c"),
) -> None:
    cfg, conn = _bootstrap(config_path, verbose=False)
    cleared = db.clear_file_errors(conn)
    conn.commit()
    console.print(f"Cleared {cleared} previous errors. Retrying...")
    token = require_bot_token()
    downloaded = files.download_pending(conn, cfg, token)
    console.print(f"Downloaded {downloaded} files")


@app.command()
def query(
    sql: str = typer.Argument(..., help="Read-only SQL query"),
    config_path: Path | None = typer.Option(None, "--config", "-c"),
    json_out: bool = typer.Option(False, "--json", help="Print as JSON instead of table"),
) -> None:
    padded = f" {sql.upper().strip()} "
    forbidden = (" INSERT ", " UPDATE ", " DELETE ", " DROP ", " ALTER ", " REPLACE ", " CREATE ", " TRUNCATE ", " ATTACH ", " DETACH ", " PRAGMA ", " VACUUM ")
    if any(kw in padded for kw in forbidden):
        console.print("[red]Refusing: query must be read-only.[/red]")
        raise typer.Exit(code=2)
    cfg, conn = _bootstrap(config_path, verbose=False)
    try:
        rows = conn.execute(sql).fetchall()
    except sqlite3.DatabaseError as e:
        console.print(f"[red]SQL error: {e}[/red]")
        raise typer.Exit(code=2) from e
    if not rows:
        console.print("[dim](no rows)[/dim]")
        return
    cols = list(rows[0].keys())
    if json_out:
        console.print_json(json.dumps([dict(r) for r in rows], default=str))
        return
    table = Table()
    for c in cols:
        table.add_column(c)
    for r in rows:
        table.add_row(*[("" if r[c] is None else str(r[c])) for c in cols])
    console.print(table)


@app.command("users-sync", help="Refresh user info. Default: only users active in collected channels.")
def users_sync(
    all_workspace: bool = typer.Option(
        False, "--all", help="Fetch ALL workspace users (calls users.list, expensive)"
    ),
    config_path: Path | None = typer.Option(None, "--config", "-c"),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    cfg, conn = _bootstrap(config_path, verbose)
    token = require_bot_token()
    client = build_client(token, max_retry_count=cfg.max_retry_count)
    if all_workspace:
        count = users.refresh_all_users(conn, client, sleep_sec=cfg.rate_limit_sleep_sec)
        console.print(f"Refreshed {count} workspace users")
    else:
        count = users.resolve_unknown_users(conn, client, sleep_sec=cfg.rate_limit_sleep_sec)
        console.print(f"Resolved {count} channel-active users")
