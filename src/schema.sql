-- Trust News SQLite schema (see also src/db.py SCHEMA_SQL)
-- File: data/newsbot.db

PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS schema_meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS posts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source_id TEXT NOT NULL,
  source_handle TEXT NOT NULL,
  post_id INTEGER NOT NULL,
  text TEXT NOT NULL,
  url TEXT NOT NULL,
  image_url TEXT,
  views TEXT,
  published_at TEXT,
  status TEXT NOT NULL DEFAULT 'new',
  -- status: new|queued|failed|published|skipped:*|bootstrap|history_backfill|...
  confidence INTEGER,
  ingested_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE(source_id, post_id),
  UNIQUE(url)
);

CREATE TABLE IF NOT EXISTS queue_jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  post_id INTEGER NOT NULL UNIQUE REFERENCES posts(id) ON DELETE CASCADE,
  status TEXT NOT NULL DEFAULT 'pending',  -- pending|failed|done
  attempts INTEGER NOT NULL DEFAULT 0,
  last_error TEXT,
  result_status TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS analyses (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  post_id INTEGER NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
  label TEXT NOT NULL,
  confidence INTEGER NOT NULL,
  score INTEGER NOT NULL,
  verdict_fa TEXT,
  summary_fa TEXT,
  context_fa TEXT,
  rewritten_fa TEXT,
  quotes_json TEXT NOT NULL DEFAULT '[]',
  correct_json TEXT NOT NULL DEFAULT '[]',
  incorrect_json TEXT NOT NULL DEFAULT '[]',
  unverified_json TEXT NOT NULL DEFAULT '[]',
  reasons_json TEXT NOT NULL DEFAULT '[]',
  source_notes_json TEXT NOT NULL DEFAULT '[]',
  caveats_json TEXT NOT NULL DEFAULT '[]',
  evidence_used_json TEXT NOT NULL DEFAULT '[]',
  search_queries_json TEXT NOT NULL DEFAULT '[]',
  claim_atoms_json TEXT NOT NULL DEFAULT '[]',
  core_claim_en TEXT,
  model_used TEXT,
  should_publish INTEGER NOT NULL DEFAULT 0,
  caption_html TEXT,
  analysis_html TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS evidence_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  analysis_id INTEGER NOT NULL REFERENCES analyses(id) ON DELETE CASCADE,
  title TEXT,
  url TEXT,
  snippet TEXT,
  provider TEXT,
  lang TEXT
);

CREATE TABLE IF NOT EXISTS subscribers (
  chat_id TEXT PRIMARY KEY,
  name TEXT NOT NULL DEFAULT '',
  preference TEXT NOT NULL DEFAULT 'new_only',  -- new_only|with_history
  active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
