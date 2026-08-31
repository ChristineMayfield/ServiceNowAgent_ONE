"""
store.py — per-run working memory (SQLite).

PURPOSE: hold findings OUTSIDE the prompt so the agent can gather hundreds of
objects without blowing a small model's context window. The prompt receives a
compact ledger index; full content is fetched from here on demand.

NOT A CACHE. Every row is tagged with a run_id, and every read function below
requires a run_id — so there is no code path that can read a previous run's
rows back as fact. Instance data is re-queried live on every run, by design.

Schema:
  runs      — one row per user question
  objects   — raw content fetched during a run (code bodies, JSON results)
  summaries — LLM-compacted short summary of an object (the ledger entries)
"""

import os
import json
import sqlite3
import uuid
import datetime

from config import PURGE_RUNS_OLDER_THAN_DAYS

DB_PATH = os.path.join(os.path.dirname(__file__), "run_store.sqlite3")


def _conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    """Create tables if absent. Safe to call on every server start."""
    with _conn() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS runs (
            run_id      TEXT PRIMARY KEY,
            question    TEXT NOT NULL,
            model       TEXT,
            plan        TEXT,
            started_at  TEXT NOT NULL,
            ended_at    TEXT
        );

        CREATE TABLE IF NOT EXISTS objects (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id      TEXT NOT NULL,
            obj_type    TEXT NOT NULL,   -- business_rule | script_include | table | web_page | tool_result
            obj_key     TEXT NOT NULL,   -- sys_id, table name, or URL
            label       TEXT,            -- human-readable name
            sn_table    TEXT,            -- ServiceNow table it relates to, if any
            content     TEXT NOT NULL,   -- raw body / raw JSON / paraphrased page text
            fetched_at  TEXT NOT NULL,
            UNIQUE(run_id, obj_type, obj_key)
        );

        CREATE TABLE IF NOT EXISTS summaries (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id      TEXT NOT NULL,
            object_id   INTEGER NOT NULL,
            summary     TEXT NOT NULL,
            created_at  TEXT NOT NULL,
            FOREIGN KEY(object_id) REFERENCES objects(id)
        );

        CREATE INDEX IF NOT EXISTS idx_objects_run ON objects(run_id);
        CREATE INDEX IF NOT EXISTS idx_summaries_run ON summaries(run_id);
        """)


def _now():
    return datetime.datetime.now().isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# Runs
# ---------------------------------------------------------------------------

def start_run(question, model):
    run_id = uuid.uuid4().hex[:12]
    with _conn() as c:
        c.execute(
            "INSERT INTO runs (run_id, question, model, started_at) VALUES (?,?,?,?)",
            (run_id, question, model, _now()),
        )
    return run_id


def save_plan(run_id, plan_steps):
    with _conn() as c:
        c.execute("UPDATE runs SET plan=? WHERE run_id=?",
                  (json.dumps(plan_steps), run_id))


def end_run(run_id):
    with _conn() as c:
        c.execute("UPDATE runs SET ended_at=? WHERE run_id=?", (_now(), run_id))


def purge_old_runs():
    """Housekeeping only — these rows are never read as fact anyway."""
    cutoff = (datetime.datetime.now()
              - datetime.timedelta(days=PURGE_RUNS_OLDER_THAN_DAYS)).isoformat()
    with _conn() as c:
        old = [r["run_id"] for r in
               c.execute("SELECT run_id FROM runs WHERE started_at < ?", (cutoff,))]
        for rid in old:
            c.execute("DELETE FROM summaries WHERE run_id=?", (rid,))
            c.execute("DELETE FROM objects WHERE run_id=?", (rid,))
            c.execute("DELETE FROM runs WHERE run_id=?", (rid,))
    return len(old)


# ---------------------------------------------------------------------------
# Objects
# ---------------------------------------------------------------------------

def store_object(run_id, obj_type, obj_key, content, label=None, sn_table=None):
    """
    Store raw content outside the prompt. Returns the object's row id.
    Re-storing the same key within a run overwrites (idempotent within a run).
    """
    if not isinstance(content, str):
        content = json.dumps(content)

    with _conn() as c:
        c.execute("""
            INSERT INTO objects (run_id, obj_type, obj_key, label, sn_table,
                                 content, fetched_at)
            VALUES (?,?,?,?,?,?,?)
            ON CONFLICT(run_id, obj_type, obj_key)
            DO UPDATE SET content=excluded.content,
                          label=excluded.label,
                          sn_table=excluded.sn_table,
                          fetched_at=excluded.fetched_at
        """, (run_id, obj_type, obj_key, label, sn_table, content, _now()))

        row = c.execute(
            "SELECT id FROM objects WHERE run_id=? AND obj_type=? AND obj_key=?",
            (run_id, obj_type, obj_key),
        ).fetchone()
    return row["id"]


def get_object(run_id, object_id):
    with _conn() as c:
        row = c.execute(
            "SELECT * FROM objects WHERE run_id=? AND id=?", (run_id, object_id)
        ).fetchone()
    return dict(row) if row else None


def count_objects(run_id):
    with _conn() as c:
        row = c.execute("SELECT COUNT(*) AS n FROM objects WHERE run_id=?",
                        (run_id,)).fetchone()
    return row["n"]


# ---------------------------------------------------------------------------
# Summaries — these are what the prompt actually sees
# ---------------------------------------------------------------------------

def store_summary(run_id, object_id, summary):
    with _conn() as c:
        c.execute("DELETE FROM summaries WHERE run_id=? AND object_id=?",
                  (run_id, object_id))
        c.execute("""INSERT INTO summaries (run_id, object_id, summary, created_at)
                     VALUES (?,?,?,?)""", (run_id, object_id, summary, _now()))


def get_unsummarized(run_id, limit=50):
    """Objects fetched but not yet compacted."""
    with _conn() as c:
        return [dict(r) for r in c.execute("""
            SELECT o.id, o.obj_type, o.obj_key, o.label, o.sn_table, o.content
            FROM objects o
            LEFT JOIN summaries s ON s.object_id = o.id AND s.run_id = o.run_id
            WHERE o.run_id = ? AND s.id IS NULL
            LIMIT ?
        """, (run_id, limit))]


def search_summaries(run_id, terms, limit=15):
    """Keyword scan over this run's summaries. Returns ledger-shaped rows."""
    words = [w.lower() for w in terms.split() if len(w) > 2]
    with _conn() as c:
        rows = [dict(r) for r in c.execute("""
            SELECT s.object_id, s.summary, o.obj_type, o.obj_key, o.label, o.sn_table
            FROM summaries s JOIN objects o ON o.id = s.object_id
            WHERE s.run_id = ?
        """, (run_id,))]

    if not words:
        return rows[:limit]

    scored = []
    for r in rows:
        hay = f"{r['summary']} {r['label'] or ''} {r['obj_key']}".lower()
        score = sum(1 for w in words if w in hay)
        if score:
            scored.append((score, r))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [r for _, r in scored[:limit]]


def render_ledger(run_id, max_chars):
    """
    The compact index the prompt sees instead of raw content.
    One line per summarized object: object_id, type, label, short summary.
    """
    with _conn() as c:
        rows = [dict(r) for r in c.execute("""
            SELECT s.object_id, s.summary, o.obj_type, o.label, o.sn_table
            FROM summaries s JOIN objects o ON o.id = s.object_id
            WHERE s.run_id = ?
            ORDER BY s.object_id
        """, (run_id,))]

    if not rows:
        return ""

    lines = []
    used = 0
    for r in rows:
        label = r["label"] or r["obj_type"]
        table = f" [{r['sn_table']}]" if r["sn_table"] else ""
        line = f"#{r['object_id']} {r['obj_type']}{table} {label}: {r['summary']}"
        if used + len(line) > max_chars:
            lines.append(f"...[{len(rows) - len(lines)} more entries not shown; "
                         f"use search_findings to filter]")
            break
        lines.append(line)
        used += len(line)

    return "\n".join(lines)


init_db()
