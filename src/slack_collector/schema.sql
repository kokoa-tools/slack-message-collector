PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS workspace (
  team_id TEXT PRIMARY KEY,
  name TEXT,
  domain TEXT,
  raw_json TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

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

CREATE TABLE IF NOT EXISTS users (
  id TEXT PRIMARY KEY,
  name TEXT,
  real_name TEXT,
  display_name TEXT,
  email TEXT,
  is_bot INTEGER,
  is_app_user INTEGER,
  deleted INTEGER,
  tz TEXT,
  raw_json TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
  channel_id TEXT NOT NULL,
  ts TEXT NOT NULL,
  thread_ts TEXT,
  parent_user_id TEXT,
  user_id TEXT,
  bot_id TEXT,
  app_id TEXT,
  type TEXT,
  subtype TEXT,
  text TEXT,
  reply_count INTEGER,
  reply_users_count INTEGER,
  latest_reply TEXT,
  is_thread_parent INTEGER,
  is_reply INTEGER,
  edited_ts TEXT,
  edited_user TEXT,
  raw_json TEXT NOT NULL,
  fetched_at TEXT NOT NULL,
  PRIMARY KEY (channel_id, ts),
  FOREIGN KEY (channel_id) REFERENCES channels(id)
);
CREATE INDEX IF NOT EXISTS idx_messages_thread  ON messages(channel_id, thread_ts);
CREATE INDEX IF NOT EXISTS idx_messages_user    ON messages(user_id);
CREATE INDEX IF NOT EXISTS idx_messages_ts_real ON messages(channel_id, CAST(ts AS REAL));

CREATE TABLE IF NOT EXISTS reactions (
  channel_id TEXT NOT NULL,
  message_ts TEXT NOT NULL,
  name TEXT NOT NULL,
  user_id TEXT NOT NULL,
  fetched_at TEXT NOT NULL,
  PRIMARY KEY (channel_id, message_ts, name, user_id),
  FOREIGN KEY (channel_id, message_ts) REFERENCES messages(channel_id, ts) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS files (
  id TEXT PRIMARY KEY,
  channel_id TEXT,
  message_ts TEXT,
  name TEXT,
  title TEXT,
  mimetype TEXT,
  filetype TEXT,
  size INTEGER,
  url_private TEXT,
  url_private_download TEXT,
  permalink TEXT,
  local_path TEXT,
  downloaded INTEGER NOT NULL DEFAULT 0,
  download_error TEXT,
  raw_json TEXT NOT NULL,
  fetched_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_files_channel ON files(channel_id);

CREATE TABLE IF NOT EXISTS sync_state (
  channel_id TEXT PRIMARY KEY,
  last_ts TEXT,
  last_full_sync_at TEXT,
  last_incremental_at TEXT,
  FOREIGN KEY (channel_id) REFERENCES channels(id)
);

CREATE TABLE IF NOT EXISTS collection_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  channel_id TEXT NOT NULL,
  mode TEXT NOT NULL,
  started_at TEXT NOT NULL,
  finished_at TEXT,
  oldest_ts TEXT,
  latest_ts TEXT,
  messages_added INTEGER NOT NULL DEFAULT 0,
  messages_updated INTEGER NOT NULL DEFAULT 0,
  threads_processed INTEGER NOT NULL DEFAULT 0,
  reactions_added INTEGER NOT NULL DEFAULT 0,
  files_seen INTEGER NOT NULL DEFAULT 0,
  files_downloaded INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL,
  error TEXT
);

CREATE TABLE IF NOT EXISTS schema_meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
INSERT OR IGNORE INTO schema_meta(key, value) VALUES ('version', '1');
