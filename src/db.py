from __future__ import annotations

import json
import logging
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from typing import Any, Iterator

from src.config import ARCHIVE_PATH, DB_PATH, QUEUE_PATH, STATE_PATH, SUBSCRIBERS_PATH
from src.models import AnalysisResult, EvidenceItem, NewsPost, Verdict

logger = logging.getLogger(__name__)

# Statuses that mean "already handled" for ingest/seen checks.
# Queued/failed stay open for resolve and are NOT "seen" in StateStore sense.
_TERMINAL_STATUSES = frozenset(
    {
        "done",
        "published",
        "bootstrap",
        "history_backfill",
        "already_processed",
        "error",
    }
)


def _is_terminal_status(status: str) -> bool:
    st = (status or "").strip()
    if st in _TERMINAL_STATUSES:
        return True
    # Any publish* status is terminal (avoid re-queue after manual tests)
    if st.startswith("published"):
        return True
    if st.startswith("skipped:") or st.startswith("dry_run:"):
        return True
    return False

SCHEMA_VERSION = 1

SCHEMA_SQL = """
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
  confidence INTEGER,
  ingested_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE(source_id, post_id),
  UNIQUE(url)
);

CREATE INDEX IF NOT EXISTS idx_posts_status ON posts(status);
CREATE INDEX IF NOT EXISTS idx_posts_source_post ON posts(source_id, post_id DESC);

CREATE TABLE IF NOT EXISTS queue_jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  post_id INTEGER NOT NULL UNIQUE REFERENCES posts(id) ON DELETE CASCADE,
  status TEXT NOT NULL DEFAULT 'pending',
  attempts INTEGER NOT NULL DEFAULT 0,
  last_error TEXT,
  result_status TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_queue_status_created ON queue_jobs(status, created_at);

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

CREATE INDEX IF NOT EXISTS idx_analyses_post_created ON analyses(post_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_analyses_created ON analyses(created_at DESC);

CREATE TABLE IF NOT EXISTS evidence_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  analysis_id INTEGER NOT NULL REFERENCES analyses(id) ON DELETE CASCADE,
  title TEXT,
  url TEXT,
  snippet TEXT,
  provider TEXT,
  lang TEXT
);

CREATE INDEX IF NOT EXISTS idx_evidence_analysis ON evidence_items(analysis_id);

CREATE TABLE IF NOT EXISTS subscribers (
  chat_id TEXT PRIMARY KEY,
  name TEXT NOT NULL DEFAULT '',
  preference TEXT NOT NULL DEFAULT 'new_only',
  active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS situation_briefings (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  period_start TEXT NOT NULL,
  period_end TEXT NOT NULL,
  headline_fa TEXT,
  narrative_fa TEXT,
  shifts_json TEXT NOT NULL DEFAULT '[]',
  hot_links_json TEXT NOT NULL DEFAULT '[]',
  risk_outlook_fa TEXT,
  confidence INTEGER NOT NULL DEFAULT 0,
  graph_json TEXT NOT NULL DEFAULT '{}',
  situation_json TEXT NOT NULL DEFAULT '{}',
  model_used TEXT,
  created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_briefings_created
  ON situation_briefings(created_at DESC);

CREATE TABLE IF NOT EXISTS situation_actors (
  id TEXT PRIMARY KEY,
  title_fa TEXT NOT NULL,
  title_en TEXT NOT NULL DEFAULT '',
  flag_code TEXT NOT NULL DEFAULT '',
  flag_emoji TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL DEFAULT 'state',
  region TEXT NOT NULL DEFAULT 'other',
  aliases_json TEXT NOT NULL DEFAULT '[]',
  source TEXT NOT NULL DEFAULT 'seed',
  active INTEGER NOT NULL DEFAULT 0,
  mention_count INTEGER NOT NULL DEFAULT 0,
  first_seen_at TEXT,
  last_seen_at TEXT,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_situation_actors_active ON situation_actors(active);
CREATE INDEX IF NOT EXISTS idx_situation_actors_mentions ON situation_actors(mention_count);

CREATE TABLE IF NOT EXISTS analysis_relations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  analysis_id INTEGER NOT NULL REFERENCES analyses(id) ON DELETE CASCADE,
  actor_a TEXT NOT NULL,
  actor_b TEXT NOT NULL,
  stance TEXT NOT NULL,
  score REAL NOT NULL DEFAULT 0,
  tension REAL NOT NULL DEFAULT 0,
  polarity REAL NOT NULL DEFAULT 0,
  context_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL,
  UNIQUE(analysis_id, actor_a, actor_b)
);
CREATE INDEX IF NOT EXISTS idx_analysis_relations_analysis
  ON analysis_relations(analysis_id);
CREATE INDEX IF NOT EXISTS idx_analysis_relations_pair
  ON analysis_relations(actor_a, actor_b);

CREATE TABLE IF NOT EXISTS situation_people (
  id TEXT PRIMARY KEY,
  name_fa TEXT NOT NULL,
  name_en TEXT NOT NULL DEFAULT '',
  country_actor_id TEXT NOT NULL DEFAULT '',
  country_fa TEXT NOT NULL DEFAULT '',
  role_fa TEXT NOT NULL DEFAULT '',
  aliases_json TEXT NOT NULL DEFAULT '[]',
  avatar_url TEXT NOT NULL DEFAULT '',
  avatar_source TEXT,
  source TEXT NOT NULL DEFAULT 'seed',
  mention_count INTEGER NOT NULL DEFAULT 0,
  first_seen_at TEXT,
  last_seen_at TEXT,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_situation_people_country
  ON situation_people(country_actor_id);
CREATE INDEX IF NOT EXISTS idx_situation_people_mentions
  ON situation_people(mention_count);

CREATE TABLE IF NOT EXISTS analysis_people (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  analysis_id INTEGER NOT NULL REFERENCES analyses(id) ON DELETE CASCADE,
  person_id TEXT NOT NULL REFERENCES situation_people(id) ON DELETE CASCADE,
  created_at TEXT NOT NULL,
  UNIQUE(analysis_id, person_id)
);
CREATE INDEX IF NOT EXISTS idx_analysis_people_analysis
  ON analysis_people(analysis_id);
CREATE INDEX IF NOT EXISTS idx_analysis_people_person
  ON analysis_people(person_id);
"""


def _utcnow() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _dumps(value: Any) -> str:
    return json.dumps(value if value is not None else [], ensure_ascii=False)


def _loads_list(raw: str | None) -> list[Any]:
    if not raw:
        return []
    try:
        data = json.loads(raw)
        return data if isinstance(data, list) else []
    except json.JSONDecodeError:
        return []


class Database:
    """SQLite persistence for posts, queue, analyses, subscribers."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or DB_PATH
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self._init_schema()
        self._maybe_migrate_json()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=60.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._lock:
            with self.connect() as conn:
                conn.executescript(SCHEMA_SQL)
                row = conn.execute(
                    "SELECT value FROM schema_meta WHERE key='version'"
                ).fetchone()
                if not row:
                    conn.execute(
                        "INSERT INTO schema_meta(key, value) VALUES ('version', ?)",
                        (str(SCHEMA_VERSION),),
                    )

    def _maybe_migrate_json(self) -> None:
        """One-time import from legacy JSON files if DB is empty."""
        with self.connect() as conn:
            count = conn.execute("SELECT COUNT(*) AS c FROM posts").fetchone()["c"]
            if count > 0:
                return

        state_path = STATE_PATH
        queue_path = QUEUE_PATH
        archive_path = ARCHIVE_PATH
        subs_path = SUBSCRIBERS_PATH

        migrated = 0
        try:
            if queue_path.exists():
                raw = json.loads(queue_path.read_text(encoding="utf-8"))
                for key, item in (raw.get("items") or {}).items():
                    post_data = item.get("post") or {}
                    try:
                        post = NewsPost.model_validate(post_data)
                    except Exception:
                        continue
                    pk = self.upsert_post(post, status="queued")
                    st = item.get("status") or "pending"
                    self._ensure_queue_row(
                        pk,
                        status=st if st in {"pending", "failed", "done"} else "pending",
                        attempts=int(item.get("attempts") or 0),
                        last_error=item.get("last_error"),
                        result_status=item.get("result_status"),
                    )
                    migrated += 1

            if state_path.exists():
                raw = json.loads(state_path.read_text(encoding="utf-8"))
                for key, meta in (raw.get("processed") or {}).items():
                    try:
                        source_id, post_id_s = key.split(":", 1)
                        post_id = int(post_id_s)
                    except Exception:
                        continue
                    status = (meta or {}).get("status") or "done"
                    conf = (meta or {}).get("confidence")
                    with self.connect() as conn:
                        row = conn.execute(
                            "SELECT id FROM posts WHERE source_id=? AND post_id=?",
                            (source_id, post_id),
                        ).fetchone()
                        if row:
                            conn.execute(
                                "UPDATE posts SET status=?, confidence=COALESCE(?, confidence), updated_at=? WHERE id=?",
                                (status, conf, _utcnow(), row["id"]),
                            )
                        else:
                            # Placeholder so ingest won't treat as brand-new
                            now = _utcnow()
                            conn.execute(
                                """
                                INSERT OR IGNORE INTO posts(
                                  source_id, source_handle, post_id, text, url,
                                  status, confidence, ingested_at, updated_at
                                ) VALUES (?, ?, ?, '', ?, ?, ?, ?, ?)
                                """,
                                (
                                    source_id,
                                    source_id,
                                    post_id,
                                    f"https://t.me/{source_id}/{post_id}",
                                    status,
                                    conf,
                                    now,
                                    now,
                                ),
                            )
                            migrated += 1

            if archive_path.exists():
                raw = json.loads(archive_path.read_text(encoding="utf-8"))
                for item in raw.get("items") or []:
                    # Best-effort: store as analysis without full post reconstruction
                    url = item.get("post_url") or ""
                    if not url:
                        continue
                    with self.connect() as conn:
                        post_row = conn.execute(
                            "SELECT id FROM posts WHERE url=?", (url,)
                        ).fetchone()
                        if not post_row:
                            continue
                        conn.execute(
                            """
                            INSERT INTO analyses(
                              post_id, label, confidence, score, verdict_fa, summary_fa,
                              rewritten_fa, caption_html, analysis_html, created_at
                            ) VALUES (?, ?, ?, ?, '', '', '', ?, ?, ?)
                            """,
                            (
                                post_row["id"],
                                item.get("label") or "unverified",
                                int(item.get("score") or 0),
                                int(item.get("score") or 0),
                                item.get("caption_html") or "",
                                item.get("analysis_html") or "",
                                item.get("saved_at") or _utcnow(),
                            ),
                        )

            if subs_path.exists():
                raw = json.loads(subs_path.read_text(encoding="utf-8"))
                for chat_id, row in (raw.get("users") or {}).items():
                    self.upsert_subscriber(
                        str(chat_id),
                        preference=row.get("preference") or "new_only",
                        name=row.get("name") or "",
                        active=bool(row.get("active", True)),
                    )

            if migrated:
                logger.info("Migrated legacy JSON into SQLite (%s queue/state rows touched)", migrated)
        except Exception:
            logger.exception("Legacy JSON migration skipped/failed")

    # ── posts ──────────────────────────────────────────────

    def upsert_post(self, post: NewsPost, *, status: str | None = None) -> int:
        now = _utcnow()
        with self._lock:
            with self.connect() as conn:
                existing = conn.execute(
                    "SELECT id, status FROM posts WHERE source_id=? AND post_id=?",
                    (post.source_id, post.post_id),
                ).fetchone()
                if existing:
                    conn.execute(
                        """
                        UPDATE posts SET
                          source_handle=?, text=?, url=?, image_url=?, views=?,
                          published_at=?, updated_at=?,
                          status=COALESCE(?, status)
                        WHERE id=?
                        """,
                        (
                            post.source_handle,
                            post.text,
                            post.url,
                            post.image_url,
                            post.views,
                            post.published_at.isoformat() if post.published_at else None,
                            now,
                            status,
                            existing["id"],
                        ),
                    )
                    return int(existing["id"])

                cur = conn.execute(
                    """
                    INSERT INTO posts(
                      source_id, source_handle, post_id, text, url, image_url, views,
                      published_at, status, ingested_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        post.source_id,
                        post.source_handle,
                        post.post_id,
                        post.text,
                        post.url,
                        post.image_url,
                        post.views,
                        post.published_at.isoformat() if post.published_at else None,
                        status or "new",
                        now,
                        now,
                    ),
                )
                return int(cur.lastrowid)

    def get_post(self, source_id: str, post_id: int) -> NewsPost | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM posts WHERE source_id=? AND post_id=?",
                (source_id, post_id),
            ).fetchone()
        return self._row_to_post(row) if row else None

    def is_seen(self, source_id: str, post_id: int) -> bool:
        """True if post was fully handled (matches legacy StateStore.seen)."""
        with self.connect() as conn:
            row = conn.execute(
                "SELECT status FROM posts WHERE source_id=? AND post_id=?",
                (source_id, post_id),
            ).fetchone()
            if not row:
                return False
            return _is_terminal_status(row["status"] or "")

    def has_any_posts(self) -> bool:
        with self.connect() as conn:
            row = conn.execute("SELECT 1 FROM posts LIMIT 1").fetchone()
            return row is not None

    def mark_post_status(
        self,
        source_id: str,
        post_id: int,
        *,
        status: str,
        confidence: int | None = None,
    ) -> None:
        now = _utcnow()
        with self._lock:
            with self.connect() as conn:
                row = conn.execute(
                    "SELECT id FROM posts WHERE source_id=? AND post_id=?",
                    (source_id, post_id),
                ).fetchone()
                if row:
                    conn.execute(
                        """
                        UPDATE posts SET status=?, confidence=COALESCE(?, confidence), updated_at=?
                        WHERE id=?
                        """,
                        (status, confidence, now, row["id"]),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO posts(
                          source_id, source_handle, post_id, text, url,
                          status, confidence, ingested_at, updated_at
                        ) VALUES (?, ?, ?, '', ?, ?, ?, ?, ?)
                        """,
                        (
                            source_id,
                            source_id,
                            post_id,
                            f"https://t.me/{source_id}/{post_id}",
                            status,
                            confidence,
                            now,
                            now,
                        ),
                    )

    @staticmethod
    def _row_to_post(row: sqlite3.Row) -> NewsPost:
        published = None
        if row["published_at"]:
            try:
                published = datetime.fromisoformat(row["published_at"])
            except Exception:
                published = None
        return NewsPost(
            source_id=row["source_id"],
            source_handle=row["source_handle"],
            post_id=int(row["post_id"]),
            text=row["text"] or "",
            url=row["url"],
            published_at=published,
            views=row["views"],
            image_url=row["image_url"],
        )

    # ── queue ──────────────────────────────────────────────

    def _ensure_queue_row(
        self,
        post_pk: int,
        *,
        status: str = "pending",
        attempts: int = 0,
        last_error: str | None = None,
        result_status: str | None = None,
    ) -> None:
        now = _utcnow()
        with self.connect() as conn:
            existing = conn.execute(
                "SELECT id FROM queue_jobs WHERE post_id=?", (post_pk,)
            ).fetchone()
            if existing:
                return
            conn.execute(
                """
                INSERT INTO queue_jobs(
                  post_id, status, attempts, last_error, result_status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (post_pk, status, attempts, last_error, result_status, now, now),
            )

    def enqueue(self, post: NewsPost) -> bool:
        """Insert/update post and create pending queue job if none exists."""
        with self._lock:
            pk = self.upsert_post(post, status="queued")
            with self.connect() as conn:
                existing = conn.execute(
                    "SELECT status FROM queue_jobs WHERE post_id=?", (pk,)
                ).fetchone()
                if existing:
                    return False
                now = _utcnow()
                conn.execute(
                    """
                    INSERT INTO queue_jobs(post_id, status, attempts, created_at, updated_at)
                    VALUES (?, 'pending', 0, ?, ?)
                    """,
                    (pk, now, now),
                )
                conn.execute(
                    "UPDATE posts SET status='queued', updated_at=? WHERE id=?",
                    (now, pk),
                )
                return True

    def get_open_jobs(
        self, *, limit: int | None = None
    ) -> list[tuple[str, NewsPost, dict[str, Any]]]:
        sql = """
          SELECT q.id AS job_id, q.status AS q_status, q.attempts, q.last_error,
                 q.created_at AS q_created, p.*
          FROM queue_jobs q
          JOIN posts p ON p.id = q.post_id
          WHERE q.status IN ('pending', 'failed')
          ORDER BY CASE q.status WHEN 'pending' THEN 0 ELSE 1 END,
                   COALESCE(p.published_at, q.created_at) DESC,
                   p.post_id DESC
        """
        if limit is not None:
            sql += f" LIMIT {int(limit)}"
        with self.connect() as conn:
            rows = conn.execute(sql).fetchall()
        out: list[tuple[str, NewsPost, dict[str, Any]]] = []
        for row in rows:
            post = self._row_to_post(row)
            key = f"{post.source_id}:{post.post_id}"
            meta = {
                "job_id": row["job_id"],
                "status": row["q_status"],
                "attempts": row["attempts"],
                "last_error": row["last_error"],
                "created_at": row["q_created"],
            }
            out.append((key, post, meta))
        return out

    def mark_job_failed(self, key: str, error: str) -> None:
        source_id, post_id_s = key.split(":", 1)
        post_id = int(post_id_s)
        now = _utcnow()
        with self._lock:
            with self.connect() as conn:
                row = conn.execute(
                    "SELECT id FROM posts WHERE source_id=? AND post_id=?",
                    (source_id, post_id),
                ).fetchone()
                if not row:
                    return
                conn.execute(
                    """
                    UPDATE queue_jobs SET
                      status='failed',
                      attempts=attempts+1,
                      last_error=?,
                      updated_at=?
                    WHERE post_id=?
                    """,
                    ((error or "")[:500], now, row["id"]),
                )
                conn.execute(
                    "UPDATE posts SET status='failed', updated_at=? WHERE id=?",
                    (now, row["id"]),
                )

    def mark_job_done(self, key: str, *, result_status: str) -> None:
        source_id, post_id_s = key.split(":", 1)
        post_id = int(post_id_s)
        now = _utcnow()
        with self._lock:
            with self.connect() as conn:
                row = conn.execute(
                    "SELECT id FROM posts WHERE source_id=? AND post_id=?",
                    (source_id, post_id),
                ).fetchone()
                if not row:
                    return
                conn.execute(
                    """
                    UPDATE queue_jobs SET
                      status='done',
                      attempts=attempts+1,
                      last_error=NULL,
                      result_status=?,
                      updated_at=?
                    WHERE post_id=?
                    """,
                    (result_status, now, row["id"]),
                )
                conn.execute(
                    "UPDATE posts SET status=?, updated_at=? WHERE id=?",
                    (result_status, now, row["id"]),
                )

    def reopen_failed(self) -> int:
        now = _utcnow()
        with self._lock:
            with self.connect() as conn:
                cur = conn.execute(
                    """
                    UPDATE queue_jobs SET status='pending', updated_at=?
                    WHERE status='failed'
                    """,
                    (now,),
                )
                conn.execute(
                    "UPDATE posts SET status='queued', updated_at=? WHERE status='failed'",
                    (now,),
                )
                return int(cur.rowcount or 0)

    def reopen_post_for_analysis(self, source_id: str, post_id: int) -> bool:
        """Force a previously skipped/stuck post back onto the pending queue."""
        now = _utcnow()
        with self._lock:
            with self.connect() as conn:
                row = conn.execute(
                    "SELECT id FROM posts WHERE source_id=? AND post_id=?",
                    (source_id, post_id),
                ).fetchone()
                if not row:
                    return False
                pk = int(row["id"])
                conn.execute(
                    "UPDATE posts SET status='queued', updated_at=? WHERE id=?",
                    (now, pk),
                )
                job = conn.execute(
                    "SELECT id, status FROM queue_jobs WHERE post_id=?", (pk,)
                ).fetchone()
                if job:
                    conn.execute(
                        """
                        UPDATE queue_jobs SET
                          status='pending', attempts=0, last_error=NULL,
                          result_status=NULL, updated_at=?
                        WHERE id=?
                        """,
                        (now, job["id"]),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO queue_jobs(post_id, status, attempts, created_at, updated_at)
                        VALUES (?, 'pending', 0, ?, ?)
                        """,
                        (pk, now, now),
                    )
                return True

    def heal_status_desync(self) -> dict[str, int]:
        """
        Fix posts stuck as 'queued' while their queue job is already done,
        and mark published analyses that somehow lost terminal status.
        """
        now = _utcnow()
        fixed = {"queued_done": 0, "orphan_queued": 0}
        with self._lock:
            with self.connect() as conn:
                rows = conn.execute(
                    """
                    SELECT p.id AS pid, q.result_status
                    FROM posts p
                    JOIN queue_jobs q ON q.post_id = p.id
                    WHERE p.status = 'queued' AND q.status = 'done'
                    """
                ).fetchall()
                for r in rows:
                    st = r["result_status"] or "published"
                    if not (
                        st.startswith("skipped:")
                        or st.startswith("published")
                        or st in _TERMINAL_STATUSES
                    ):
                        st = "published"
                    conn.execute(
                        "UPDATE posts SET status=?, updated_at=? WHERE id=?",
                        (st, now, r["pid"]),
                    )
                    fixed["queued_done"] += 1
                # Any post with analysis still open/queued → close as published
                rows2 = conn.execute(
                    """
                    SELECT p.id AS pid, q.id AS qid, q.status AS qst
                    FROM posts p
                    LEFT JOIN queue_jobs q ON q.post_id = p.id
                    WHERE EXISTS (SELECT 1 FROM analyses a WHERE a.post_id = p.id)
                      AND (
                        p.status IN ('queued', 'failed', 'new')
                        OR q.status IN ('pending', 'failed')
                      )
                    """
                ).fetchall()
                seen_pid: set[int] = set()
                for r in rows2:
                    pid = int(r["pid"])
                    if pid not in seen_pid:
                        conn.execute(
                            "UPDATE posts SET status='published', updated_at=? WHERE id=?",
                            (now, pid),
                        )
                        seen_pid.add(pid)
                        fixed["orphan_queued"] += 1
                    if r["qid"] is not None and r["qst"] in {"pending", "failed"}:
                        conn.execute(
                            """
                            UPDATE queue_jobs SET
                              status='done', result_status='published',
                              last_error=NULL, updated_at=?
                            WHERE id=?
                            """,
                            (now, r["qid"]),
                        )
        return fixed

    def list_skipped_posts(
        self,
        *,
        categories: tuple[str, ...] = ("satire_commentary",),
        limit: int = 200,
        max_age_hours: int | None = 72,
    ) -> list[NewsPost]:
        likes = [f"skipped:{c}" for c in categories]
        if not likes:
            return []
        placeholders = ",".join("?" for _ in likes)
        sql = f"""
            SELECT * FROM posts
            WHERE status IN ({placeholders})
        """
        params: list[Any] = list(likes)
        if max_age_hours is not None:
            # Keep retriage fresh — don't flood channel with old skips
            sql += """
              AND datetime(COALESCE(published_at, ingested_at, updated_at))
                  >= datetime('now', ?)
            """
            params.append(f"-{int(max_age_hours)} hours")
        sql += " ORDER BY post_id DESC LIMIT ?"
        params.append(int(limit))
        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_post(r) for r in rows]

    def prune_done_jobs(self, *, keep: int = 300) -> int:
        with self._lock:
            with self.connect() as conn:
                rows = conn.execute(
                    """
                    SELECT id FROM queue_jobs WHERE status='done'
                    ORDER BY updated_at ASC
                    """
                ).fetchall()
                if len(rows) <= keep:
                    return 0
                drop_ids = [r["id"] for r in rows[: len(rows) - keep]]
                conn.executemany(
                    "DELETE FROM queue_jobs WHERE id=?",
                    [(i,) for i in drop_ids],
                )
                return len(drop_ids)

    def queue_stats(self) -> dict[str, int]:
        with self.connect() as conn:
            counts = {"pending": 0, "failed": 0, "done": 0, "total": 0}
            for row in conn.execute(
                "SELECT status, COUNT(*) AS c FROM queue_jobs GROUP BY status"
            ):
                st = row["status"]
                if st in counts:
                    counts[st] = int(row["c"])
                counts["total"] += int(row["c"])
            return counts

    def queue_summary_lines(self, *, limit: int = 20) -> list[str]:
        lines = []
        for key, post, meta in self.get_open_jobs(limit=limit):
            err = meta.get("last_error") or ""
            err_s = f" — {err[:80]}" if err else ""
            lines.append(
                f"[{meta.get('status')}] {key} attempts={meta.get('attempts', 0)} "
                f"{post.url}{err_s}"
            )
        return lines

    # ── analyses ───────────────────────────────────────────

    def save_analysis(
        self,
        result: AnalysisResult,
        *,
        caption_html: str | None = None,
        analysis_html: str | None = None,
    ) -> int:
        if caption_html is None or analysis_html is None:
            from src.telegram.publisher import format_main_caption, format_trustnews_reply

            caption_html = caption_html if caption_html is not None else format_main_caption(result)
            analysis_html = (
                analysis_html if analysis_html is not None else format_trustnews_reply(result)
            )

        pk = self.upsert_post(result.post)
        v = result.verdict
        now = _utcnow()
        with self._lock:
            with self.connect() as conn:
                cur = conn.execute(
                    """
                    INSERT INTO analyses(
                      post_id, label, confidence, score, verdict_fa, summary_fa, context_fa,
                      rewritten_fa, quotes_json, correct_json, incorrect_json, unverified_json,
                      reasons_json, source_notes_json, caveats_json, evidence_used_json,
                      search_queries_json, claim_atoms_json, core_claim_en, model_used,
                      should_publish, caption_html, analysis_html, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        pk,
                        v.label,
                        int(v.confidence),
                        int(v.score),
                        v.verdict_fa,
                        v.summary_fa,
                        v.context_fa,
                        v.rewritten_fa,
                        _dumps(v.quotes_fa),
                        _dumps(v.correct_points_fa),
                        _dumps(v.incorrect_points_fa),
                        _dumps(v.unverified_points_fa),
                        _dumps(v.reasons_fa),
                        _dumps(v.source_notes_fa),
                        _dumps(v.caveats_fa),
                        _dumps(v.evidence_used),
                        _dumps(result.search_queries),
                        _dumps(result.claim_atoms),
                        result.core_claim_en,
                        result.model_used,
                        1 if result.should_publish else 0,
                        caption_html or "",
                        analysis_html or "",
                        now,
                    ),
                )
                analysis_id = int(cur.lastrowid)
                for e in result.evidence:
                    conn.execute(
                        """
                        INSERT INTO evidence_items(analysis_id, title, url, snippet, provider, lang)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (analysis_id, e.title, e.url, e.snippet, e.provider, e.lang),
                    )
                return analysis_id

    def latest_archive(self, *, limit: int = 5) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT a.*, p.url AS post_url, p.image_url
                FROM analyses a
                JOIN posts p ON p.id = a.post_id
                ORDER BY a.created_at DESC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        items = []
        for row in rows:
            items.append(
                {
                    "saved_at": row["created_at"],
                    "post_url": row["post_url"],
                    "image_url": row["image_url"],
                    "score": row["score"],
                    "label": row["label"],
                    "caption_html": row["caption_html"] or "",
                    "analysis_html": row["analysis_html"] or "",
                }
            )
        return items

    def get_analysis_result(self, analysis_id: int) -> AnalysisResult | None:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT a.*, p.source_id, p.source_handle, p.post_id AS src_post_id,
                       p.text, p.url, p.image_url, p.views, p.published_at
                FROM analyses a
                JOIN posts p ON p.id = a.post_id
                WHERE a.id=?
                """,
                (analysis_id,),
            ).fetchone()
            if not row:
                return None
            ev_rows = conn.execute(
                "SELECT * FROM evidence_items WHERE analysis_id=?",
                (analysis_id,),
            ).fetchall()

        published = None
        if row["published_at"]:
            try:
                published = datetime.fromisoformat(row["published_at"])
            except Exception:
                published = None
        post = NewsPost(
            source_id=row["source_id"],
            source_handle=row["source_handle"],
            post_id=int(row["src_post_id"]),
            text=row["text"] or "",
            url=row["url"],
            published_at=published,
            views=row["views"],
            image_url=row["image_url"],
        )
        verdict = Verdict(
            label=row["label"],  # type: ignore[arg-type]
            confidence=int(row["confidence"] or 0),
            score=int(row["score"] or 0),
            verdict_fa=row["verdict_fa"] or "",
            summary_fa=row["summary_fa"] or "",
            context_fa=row["context_fa"] or "",
            rewritten_fa=row["rewritten_fa"] or "",
            quotes_fa=[str(x) for x in _loads_list(row["quotes_json"])],
            correct_points_fa=[str(x) for x in _loads_list(row["correct_json"])],
            incorrect_points_fa=[str(x) for x in _loads_list(row["incorrect_json"])],
            unverified_points_fa=[str(x) for x in _loads_list(row["unverified_json"])],
            reasons_fa=[str(x) for x in _loads_list(row["reasons_json"])],
            source_notes_fa=[str(x) for x in _loads_list(row["source_notes_json"])],
            caveats_fa=[str(x) for x in _loads_list(row["caveats_json"])],
            evidence_used=[str(x) for x in _loads_list(row["evidence_used_json"])],
        )
        evidence = [
            EvidenceItem(
                title=e["title"] or "",
                url=e["url"] or "",
                snippet=e["snippet"] or "",
                provider=e["provider"] or "",
                lang=e["lang"] or "",
            )
            for e in ev_rows
        ]
        return AnalysisResult(
            post=post,
            evidence=evidence,
            verdict=verdict,
            model_used=row["model_used"] or "",
            should_publish=bool(row["should_publish"]),
            search_queries=[str(x) for x in _loads_list(row["search_queries_json"])],
            core_claim_en=row["core_claim_en"] or "",
            claim_atoms=[str(x) for x in _loads_list(row["claim_atoms_json"])],
        )

    # ── subscribers ────────────────────────────────────────

    def upsert_subscriber(
        self,
        chat_id: str,
        *,
        preference: str = "new_only",
        name: str = "",
        active: bool = True,
    ) -> None:
        now = _utcnow()
        with self._lock:
            with self.connect() as conn:
                existing = conn.execute(
                    "SELECT chat_id, created_at FROM subscribers WHERE chat_id=?",
                    (str(chat_id),),
                ).fetchone()
                if existing:
                    conn.execute(
                        """
                        UPDATE subscribers SET
                          preference=?, name=COALESCE(NULLIF(?, ''), name),
                          active=?, updated_at=?
                        WHERE chat_id=?
                        """,
                        (preference, name, 1 if active else 0, now, str(chat_id)),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO subscribers(chat_id, name, preference, active, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (str(chat_id), name, preference, 1 if active else 0, now, now),
                    )

    def active_chat_ids(self) -> list[str]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT chat_id FROM subscribers WHERE active=1"
            ).fetchall()
        return [str(r["chat_id"]) for r in rows]

    def get_subscriber(self, chat_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM subscribers WHERE chat_id=?",
                (str(chat_id),),
            ).fetchone()
        if not row:
            return None
        return {
            "preference": row["preference"],
            "name": row["name"],
            "active": bool(row["active"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }


_db: Database | None = None
_db_lock = RLock()


def get_db() -> Database:
    global _db
    with _db_lock:
        if _db is None:
            _db = Database()
        return _db
