# Slack Data Collector - Implementation Plan

## 1. Problem Statement & Goals

Build a CLI tool that collects EVERY piece of metadata from one or more Slack channels and stores it in a format that is easy to query, audit, and re-process.

User-stated requirements (verbatim, translated from Korean):

1. Must support multiple Slack channels.
2. Must operate simply (low operational friction).
3. After collecting prior messages, subsequent messages must continue to be collected incrementally.
4. No duplicate collection.
5. Collect as much metadata as possible.
6. Data must be in a format that is easy to query, investigate, and re-process.
7. Repo must be safe to push to GitHub (no secrets committed).
8. README.md must document usage.
9. If any specialized tech is needed during the project, research it and optionally produce a `skill` document for future agent use.
10. Plan must be reviewed/iterated until no issues remain BEFORE implementation begins.

## 2. Non-Goals (explicit)

- This is NOT a real-time event listener. We pull on demand via cron/manual command. No Socket Mode, no Events API server.
- This is NOT a Slack data browser/UI. Query is via SQL (sqlite3 / DBeaver / etc) or downstream pandas.
- We do NOT attempt to recover messages that have already been hard-deleted from Slack before we first synced them.
- We do NOT use user tokens (xoxs, xoxc, browser-scraped). Bot token only - safe, supported, ToS-compliant.

## 3. Stack & Key Dependencies

| Concern | Choice | Reason |
|---|---|---|
| Language | Python 3.10+ | Mature official SDK, easy install, good for data work |
| Slack API | `slack_sdk` (official, slackapi/python-slack-sdk) | 5481+ snippets, official, has `RateLimitErrorRetryHandler` |
| Storage | SQLite (primary) + raw JSON archive (audit) | Single-file, query-friendly, no server; matches slackdump's choice |
| Config | `.env` (secrets via `python-dotenv`) + `config.yaml` (channels, options) | GitHub-safe |
| CLI | `typer` or `click` | Standard, easy subcommands |
| HTTP retry | Built-in `RateLimitErrorRetryHandler` + manual sleep between paginated calls | Quoted source: docs/english/web.md of python-slack-sdk |
| Logging | stdlib `logging` | Boring, works |
| Packaging | `pyproject.toml` + `uv`/`pip install -e .` | Modern, simple |

We choose `typer` over `click` because it auto-generates `--help` from type hints, smaller code.

## 4. Required OAuth Scopes (Bot Token)

Justified by Slack docs (citations in research notes):

- `channels:history` - read messages in public channels
- `groups:history` - read messages in private channels the bot is invited to
- `im:history` - DMs to/from the bot (optional - only if user wants DM collection)
- `mpim:history` - multi-person DMs (optional)
- `channels:read` - list public channels, channel metadata
- `groups:read` - list private channels, metadata
- `users:read` - resolve user IDs
- `users.profile:read` - full profile (display name, email if available)
- `files:read` - download attached files (needs Authorization header)
- `reactions:read` - emoji reactions (also embedded in message payload, but explicit scope is needed for some workspaces)
- `team:read` - workspace name/id (one-time fetch, nice metadata)

README will list all of these with copy/paste instructions and a manifest YAML for easy install.

## 5. Storage Schema (SQLite)

Single file: `data/slack.db`.

```sql
PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;

-- Workspace info (one row)
CREATE TABLE IF NOT EXISTS workspace (
  team_id TEXT PRIMARY KEY,
  name TEXT,
  domain TEXT,
  raw_json TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

-- Channels (one row per channel)
CREATE TABLE IF NOT EXISTS channels (
  id TEXT PRIMARY KEY,
  name TEXT,
  is_private INTEGER,
  is_archived INTEGER,
  is_member INTEGER,
  created INTEGER,
  topic TEXT,
  purpose TEXT,
  raw_json TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

-- Users (one row per user)
CREATE TABLE IF NOT EXISTS users (
  id TEXT PRIMARY KEY,
  name TEXT,                       -- @handle
  real_name TEXT,
  display_name TEXT,
  email TEXT,                      -- nullable
  is_bot INTEGER,
  is_app_user INTEGER,
  deleted INTEGER,
  tz TEXT,
  raw_json TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

-- Messages (one row per (channel, ts))
CREATE TABLE IF NOT EXISTS messages (
  channel_id TEXT NOT NULL,
  ts TEXT NOT NULL,
  thread_ts TEXT,                 -- equal to ts if this is a parent of a thread, or parent ts if reply
  parent_user_id TEXT,
  user_id TEXT,                   -- nullable (system messages)
  bot_id TEXT,
  app_id TEXT,
  type TEXT,
  subtype TEXT,
  text TEXT,
  reply_count INTEGER,
  reply_users_count INTEGER,
  latest_reply TEXT,              -- ts of latest reply
  is_thread_parent INTEGER,       -- 1 if has thread, 0 otherwise
  is_reply INTEGER,               -- 1 if thread_ts != ts
  edited_ts TEXT,                 -- if edited
  edited_user TEXT,
  raw_json TEXT NOT NULL,         -- complete message object incl. blocks, files refs, etc
  fetched_at TEXT NOT NULL,
  PRIMARY KEY (channel_id, ts),
  FOREIGN KEY (channel_id) REFERENCES channels(id)
);
CREATE INDEX IF NOT EXISTS idx_messages_thread ON messages(channel_id, thread_ts);
CREATE INDEX IF NOT EXISTS idx_messages_user   ON messages(user_id);
CREATE INDEX IF NOT EXISTS idx_messages_ts_num ON messages(channel_id, CAST(ts AS REAL));

-- Reactions (flattened for easy query)
CREATE TABLE IF NOT EXISTS reactions (
  channel_id TEXT NOT NULL,
  message_ts TEXT NOT NULL,
  name TEXT NOT NULL,
  user_id TEXT NOT NULL,
  fetched_at TEXT NOT NULL,
  PRIMARY KEY (channel_id, message_ts, name, user_id),
  FOREIGN KEY (channel_id, message_ts) REFERENCES messages(channel_id, ts) ON DELETE CASCADE
);

-- Files (one row per Slack file ID; a file can be shared in many messages but Slack returns one canonical id)
CREATE TABLE IF NOT EXISTS files (
  id TEXT PRIMARY KEY,
  channel_id TEXT,                 -- first channel where we saw it
  message_ts TEXT,                 -- message that referenced it
  name TEXT,
  title TEXT,
  mimetype TEXT,
  filetype TEXT,
  size INTEGER,
  url_private TEXT,
  url_private_download TEXT,
  permalink TEXT,
  local_path TEXT,                 -- relative to data_dir, NULL if not downloaded
  downloaded INTEGER DEFAULT 0,
  download_error TEXT,             -- last error if download failed
  raw_json TEXT NOT NULL,
  fetched_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_files_channel ON files(channel_id);

-- Per-channel sync state (drives incremental)
CREATE TABLE IF NOT EXISTS sync_state (
  channel_id TEXT PRIMARY KEY,
  last_ts TEXT,                    -- ts of latest message we successfully stored
  last_full_sync_at TEXT,          -- ISO timestamp of last completed backfill
  last_incremental_at TEXT,        -- ISO timestamp of last incremental run
  FOREIGN KEY (channel_id) REFERENCES channels(id)
);

-- Audit trail of every run
CREATE TABLE IF NOT EXISTS collection_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  channel_id TEXT NOT NULL,
  mode TEXT NOT NULL,              -- 'full' | 'incremental'
  started_at TEXT NOT NULL,
  finished_at TEXT,
  oldest_ts TEXT,
  latest_ts TEXT,
  messages_added INTEGER DEFAULT 0,
  messages_updated INTEGER DEFAULT 0,
  threads_processed INTEGER DEFAULT 0,
  reactions_added INTEGER DEFAULT 0,
  files_downloaded INTEGER DEFAULT 0,
  status TEXT,                     -- 'running' | 'success' | 'failed'
  error TEXT
);

-- Schema version for migrations
CREATE TABLE IF NOT EXISTS schema_meta (
  key TEXT PRIMARY KEY,
  value TEXT
);
INSERT OR IGNORE INTO schema_meta(key, value) VALUES ('version', '1');
```

Design choices:

- `raw_json TEXT NOT NULL` on every entity table is the **source of truth**. Top-level columns are indexed projections for fast queries. If the user later realizes they need a field we didn't index, it's already in `raw_json`.
- `PRIMARY KEY (channel_id, ts)` for messages -> `INSERT OR IGNORE` gives us natural dedupe (requirement #4).
- `WAL` mode -> safe concurrent reads while syncing.
- `CAST(ts AS REAL)` index -> efficient time-range queries (`WHERE ts BETWEEN '...' AND '...'`).
- `FOREIGN KEY` on reactions -> automatic cleanup if a message row is ever rebuilt.

## 6. Incremental Sync Algorithm

For each tracked channel, one run does:

```
PHASE 0: refresh channel metadata
  channels.info(channel_id) -> UPSERT into channels

PHASE 1: fetch new parent messages
  last_ts = SELECT last_ts FROM sync_state WHERE channel_id = ?
  if last_ts is NULL:
    mode = 'full', oldest = '0', inclusive=False
  else:
    mode = 'incremental', oldest = last_ts, inclusive=False   # excludes the boundary
  cursor = None
  newest_seen_ts = last_ts
  while True:
    resp = conversations.history(channel, oldest=oldest, cursor=cursor,
                                  limit=200, include_all_metadata=True)
    for m in resp.messages:
      INSERT OR IGNORE INTO messages(...)
      newest_seen_ts = max(newest_seen_ts, m.ts)
      if m.has_reactions: upsert reactions
      if m.has_files: upsert files (queue for download)
    if not resp.has_more or not resp.next_cursor: break
    cursor = resp.next_cursor
    sleep(rate_limit_sleep_sec)
  # Save progress immediately so a crash doesn't lose it
  UPDATE sync_state SET last_ts = newest_seen_ts ...

PHASE 2: fetch new replies for active threads
  # Active = thread parent exists, reply_count > 0, and either
  #   (a) we don't have replies up to its latest_reply, OR
  #   (b) the latest_reply was within lookback_days
  active_threads = SELECT ts, latest_reply FROM messages
                   WHERE channel_id = ? AND is_thread_parent = 1
                     AND CAST(latest_reply AS REAL) >= (now - lookback_days*86400)
  for parent in active_threads:
    cursor = None
    while True:
      resp = conversations.replies(channel, ts=parent.ts, cursor=cursor,
                                    limit=200, include_all_metadata=True)
      for m in resp.messages:
        INSERT OR IGNORE INTO messages(...)   # includes parent again - idempotent
        upsert reactions / files
      if not resp.has_more or not resp.next_cursor: break
      cursor = resp.next_cursor
      sleep(rate_limit_sleep_sec)

PHASE 3: download files (optional, gated by config.download_files)
  for f in SELECT * FROM files WHERE downloaded = 0 AND download_error IS NULL:
    download with Authorization: Bearer <token>
    save to data/files/<channel_id>/<file_id>/<safe_name>
    UPDATE files SET local_path=..., downloaded=1

PHASE 4: refresh users referenced by any message we don't have, or whose row is older than X days
  unknown_user_ids = SELECT DISTINCT user_id FROM messages
                     WHERE user_id IS NOT NULL
                       AND user_id NOT IN (SELECT id FROM users)
  for uid in unknown_user_ids: users.info(uid) -> UPSERT
```

Edge-case justifications:

- **Boundary exclusion**: We pass `inclusive=False` (default) and `oldest = last_ts`. Per Slack docs: "If a message has the same timestamp as `oldest` or `latest` it will not be included." So we never re-store the boundary message and never miss one either.
- **Edits**: `INSERT OR IGNORE` keeps the first version. To capture edits, we add a separate edit-tracking strategy: if a returned message has `edited.ts > stored.edited_ts`, we `UPDATE` and bump `messages_updated`. This is a small change to the dedupe write path.
- **Deletes from history**: Hard-deleted messages disappear from `conversations.history`. We keep our stored copy. (Slack does not support recovering them, and the user explicitly wants an archive.)
- **Thread replies on old threads**: Slack lets users reply to a year-old thread. Our parent message's `latest_reply` updates in subsequent `conversations.history` calls, but only if the parent is itself within `oldest`. Slackdump's solution = `--lookback`. We adopt the same: re-fetch replies for any thread whose `latest_reply` is within `lookback_days` (default 30, configurable).
- **Atomic progress**: `last_ts` updates immediately so a crash mid-run does not cause us to re-fetch from zero.

## 7. Rate Limiting Strategy

Two layers:

1. **Reactive** (built into slack_sdk): `RateLimitErrorRetryHandler(max_retry_count=10)` parses `Retry-After` and sleeps. We append it to `client.retry_handlers`.
2. **Proactive** (our sleep between paginated calls): default `rate_limit_sleep_sec = 1.2`. Adjustable.

**Critical context for users (will be loud in README)**:
> Since 2025-05-29, NEW non-Marketplace apps are limited to 1 request/min for `conversations.history` and `limit` capped at 15. Marketplace apps and internal customer apps retain Tier 3 (50+/min). If your bot is "internal" (built and used inside your own workspace) you get Tier 3. If you publish/distribute outside Marketplace, you're stuck at 1/min - sync time for a 10k-message channel goes from minutes to 11+ hours. The tool will work either way; just know what to expect.

## 8. File Download Strategy

- Per message with `files` array, INSERT OR IGNORE into `files`.
- Separate phase iterates `downloaded=0 AND download_error IS NULL` rows.
- Use `requests.get(url_private_download, headers={"Authorization": f"Bearer {token}"}, stream=True)`.
- Write to `data/files/{channel_id}/{file_id}/{safe_filename}` where `safe_filename` = ascii-only sanitization of `name`.
- On failure: store `download_error`, continue. Never crash the whole sync.
- `slack-collector files retry` subcommand resets `download_error` and retries.

## 9. CLI Surface

```
slack-collector init                  # writes .env.example, config.example.yaml, creates data dir, prints scope checklist
slack-collector channels list         # list channels the bot can see
slack-collector channels add <id_or_name>...   # add to tracked list
slack-collector channels remove <id_or_name>
slack-collector channels tracked      # show currently tracked channels and last sync time
slack-collector sync [--channel ID]   # sync all tracked, or one
slack-collector sync --full --channel ID   # force full re-fetch (ignore last_ts)
slack-collector users sync            # refresh user directory
slack-collector files retry           # retry failed file downloads
slack-collector status                # last_ts and run history per channel
slack-collector query "<sql>"         # convenience: run read-only SQL and print as table
```

## 10. Configuration

`.env` (gitignored):
```
SLACK_BOT_TOKEN=xoxb-...
```

`config.yaml` (committed, user customizes):
```yaml
data_dir: ./data
download_files: true
lookback_days: 30
rate_limit_sleep_sec: 1.2
max_retry_count: 10
channels:
  # either IDs or names
  - C0123456789
  - general
```

`.env.example` (committed):
```
SLACK_BOT_TOKEN=xoxb-paste-your-bot-token-here
```

`.gitignore`:
```
.env
data/
.venv/
__pycache__/
*.pyc
.pytest_cache/
.ruff_cache/
.mypy_cache/
dist/
*.egg-info/
```

## 11. Project Layout

```
slack-data-collector/
├── README.md
├── pyproject.toml
├── .env.example
├── .gitignore
├── config.example.yaml
├── manifest.example.yaml         # Slack app manifest for one-click install
├── src/
│   └── slack_collector/
│       ├── __init__.py
│       ├── __main__.py
│       ├── cli.py
│       ├── config.py
│       ├── client.py             # slack_sdk wrapper with retry handler
│       ├── db.py                 # SQLite open/migrate/queries
│       ├── schema.sql
│       ├── sync.py               # the four-phase algorithm
│       ├── files.py              # file download
│       ├── users.py              # user resolution
│       └── util.py               # logging, ts helpers, filename sanitization
├── tests/
│   ├── test_db.py                # schema, dedupe behavior, sync_state updates
│   ├── test_sync.py              # mocked WebClient -> verify phase 1+2 paging
│   ├── test_files.py             # mocked HTTP -> verify retry/skip behavior
│   └── conftest.py
└── .agents/
    └── skills/
        └── slack-collector/
            └── SKILL.md          # per requirement #9
```

## 12. README Outline

1. What this is + screenshot of `slack-collector status` output
2. Why SQLite (queryable, single file, GitHub-friendly small repo)
3. Quick start (5 commands)
4. Slack app setup
   - Either: use the provided `manifest.example.yaml` (one-click install)
   - Or: manual scope-by-scope checklist
5. **Rate limit warning** (loud, accurate)
6. Configuration reference
7. Schema reference (with sample queries)
   - "Top emoji per channel"
   - "Most active users in last 30 days"
   - "All files larger than 10MB"
   - "Threads with the most replies"
8. Incremental sync: how it works, what to expect on resume, edit handling
9. GitHub safety checklist
10. Troubleshooting (`not_in_channel`, `missing_scope`, `ratelimited`, file download 401)
11. Development / contributing

## 13. Tests (mandatory before merge)

Unit tests with mocked `WebClient`:

1. **Schema bootstrap**: fresh DB -> all tables exist, indexes exist, schema_meta=1
2. **Dedupe**: Insert same message twice -> exactly one row
3. **Incremental boundary**: Given `last_ts=X`, sync passes `oldest=X` and excludes X
4. **Pagination**: 3-page mock response -> all messages stored, sync_state updated to max ts
5. **Thread replies**: parent with reply_count=5 -> conversations.replies called with parent.ts
6. **Lookback**: thread with `latest_reply` within window -> re-fetched; outside window -> not
7. **Edit detection**: stored message with `edited.ts=T1`, new fetch with `edited.ts=T2>T1` -> updated, counter incremented
8. **File download**: 200 response writes file; 401 response sets `download_error`, leaves `downloaded=0`
9. **Reaction flatten**: message with 3 reactions x 2 users each -> 6 reaction rows
10. **Idempotent reruns**: same sync run twice in a row -> zero new rows on second run

End-to-end smoke test (manual, documented in README):
- A test workspace with a single channel and a handful of messages, run `sync`, inspect DB, run `sync` again, confirm zero new rows.

## 14. Security & GitHub Safety

- `.env` gitignored; never committed
- `data/` gitignored (contains real Slack content)
- `.env.example` shows shape but no secret value
- `pyproject.toml` declares minimum versions only (no lockfile of secrets)
- README has a "Before you commit" checklist
- Add `pre-commit` hook config with `detect-secrets` (optional, mentioned)

## 15. Skill Document (requirement #9)

Per requirement, produce `.agents/skills/slack-collector/SKILL.md` describing:
- When to use this skill (any task involving "collect Slack messages", "Slack archive", "Slack channel backup")
- Key Slack API gotchas we discovered (the 2025-05-29 rate limit change, `inclusive` semantics, thread reply lookback)
- Schema overview and example queries
- Common troubleshooting (`not_in_channel`, `missing_scope`)

## 16. Acceptance Criteria (Definition of Done)

The implementation is complete when ALL of these are demonstrably true:

1. `pip install -e .` works on a clean Python 3.10+ env
2. `slack-collector init` produces all expected scaffolding
3. With a valid bot token and a test channel, `slack-collector sync` collects messages, threads, reactions, and files; second run adds zero rows
4. `slack-collector channels list` works; tracked list persists across runs
5. `slack-collector status` shows per-channel `last_ts` and run history
6. `data/slack.db` opens in `sqlite3` / DBeaver and the sample queries from README all return sensible results
7. Repository contains NO secrets (`git ls-files` reviewed)
8. README covers all sections in §12
9. All unit tests pass (`pytest`)
10. Skill document exists at the documented path

## 17. Risk Register

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| 1 req/min rate limit makes large channels too slow | High (for non-Marketplace apps) | High | Document loudly; recommend internal app classification; tool still completes, just slowly |
| `not_in_channel` error | Medium | Low | CLI prints actionable message: "Invite the bot to <name> via `/invite @<botname>`" |
| Schema needs to change later (we missed a field) | Medium | Low | `raw_json` per row preserves everything; future migrations can ADD COLUMN ... and backfill from raw_json |
| Files dir grows huge | Medium | Medium | `download_files: false` toggle; doc warns size; file rows still stored even if not downloaded |
| Slack token leaked to git | Low | High | `.env` gitignored; pre-commit detect-secrets recommended; README "before-you-commit" checklist |
| User changes channels list in `config.yaml` mid-collection | Low | Low | Tracked channels stored ALSO in DB (sync_state implicitly); removing from config doesn't drop data |
| `users.info` rate limit (Tier 4) on huge workspaces | Low | Low | Cache users 7 days; only refresh unknown IDs |

## 18. Implementation Order (delegation-friendly)

Step 1: scaffolding (`pyproject.toml`, layout, `.env.example`, `.gitignore`, basic CLI skeleton)
Step 2: `db.py` + `schema.sql` + tests for schema + dedupe
Step 3: `client.py` (slack_sdk wrapper, retry handler) + tests
Step 4: `sync.py` Phase 1 (parent messages) + tests
Step 5: `sync.py` Phase 2 (thread replies + lookback) + tests
Step 6: `sync.py` Phase 4 (users) + tests
Step 7: `files.py` (download) + tests
Step 8: CLI subcommands wiring (`channels`, `sync`, `status`, `query`)
Step 9: README + manifest.example.yaml + skill doc
Step 10: Manual end-to-end smoke test (real Slack workspace) + `git init`/`git add`/local verification (no push without user approval)

## 19. Open Questions for User

1. **Language**: Python is the plan. Acceptable, or prefer Node.js? (Both have official SDKs; Python recommended for data-analysis ergonomics.)
2. **DM/MPIM collection**: should we include `im:history` / `mpim:history` in the scope list, or stick to public+private channels only?
3. **File downloads default**: ON (collect everything, larger repo) or OFF (metadata only, lean repo) by default?
4. **First commit / push**: should I make a git commit after implementation? Should I push? (Default per Sisyphus protocol: NEITHER without explicit approval.)
5. **App distribution category**: are you building this as an "internal" Slack app (Tier 3, fast) or planning to distribute outside Marketplace (1 req/min, slow)? This affects expected sync time but not the tool itself.

## 20. What This Plan Does NOT Cover (intentionally out of scope)

- No web UI / dashboard
- No real-time event subscription
- No Slack search via search.messages (requires user token, ToS-restricted)
- No analytics layer (the user has SQL; pandas is one line away)
- No multi-workspace support in v1 (single workspace per DB; documented)
