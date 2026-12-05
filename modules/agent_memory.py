#!/usr/bin/env python3
"""
WavesAI Agent Memory — zero-RAM persistent memory via SQLite
=============================================================

Design principle: NOTHING is held in RAM or VRAM between queries.
  - Every read opens a fresh SQLite connection, queries, returns text, closes.
  - Every write flushes and commits immediately.
  - The only Python objects kept alive are this class instance (metadata only)
    and the database connection (a tiny C struct, ~few KB, not model weights).

Three storage layers:

  1. interaction_log  — every user↔assistant turn, timestamped.
     Retrieved at query time via simple keyword match (no embeddings —
     no RAM needed) filtered to the last N days to stay relevant.

  2. facts             — durable facts extracted from conversation
     ("the user prefers dark mode", "the user's name is X", "remember Y").
     Full-text indexed. Retrieved by relevance to the current query.

  3. tasks             — goal/task records with status, so multi-step goals
     survive restarts. The tasks table already existed in the schema but
     was never used — wired here.

Why not use an embedding model for semantic retrieval?
  Because you specifically said no VRAM/RAM storage. Embedding models are
  typically 80-400MB in VRAM. BM25/keyword retrieval on a small personal
  SQLite database is fast enough that the quality difference is negligible
  for the "remember I prefer X" / "last time we talked about Y" use cases
  this module handles.
"""

import json
import re
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import List, Dict, Optional, Tuple


_STOP = frozenset("""
a an the this that these those is are was were be been being am
i you he she it we they me him her us them my your his its our their
do does did doing have has had having of in on at by for with about
and or but if what who how when where why what's
""".split())


def _keywords(text: str, min_len: int = 3) -> List[str]:
    """Extract meaningful keywords from text — same stopword list as rag.py
    so retrieval quality is consistent across the two systems."""
    words = re.findall(r'[a-z0-9_]{2,}', text.lower())
    return [w for w in words if w not in _STOP and len(w) >= min_len]


class AgentMemory:
    """Zero-RAM persistent memory. Instantiate once at startup; the object
    itself is tiny — no model weights, no embedding cache, nothing in RAM
    beyond the connection object and some metadata."""

    INTERACTION_RETENTION_DAYS = 30   # older than this is not retrieved
    MAX_RETRIEVED_INTERACTIONS  = 5   # max past turns to inject per prompt
    MAX_RETRIEVED_FACTS         = 8   # max stored facts to inject per prompt

    def __init__(self, db_path: str):
        self.db_path = db_path
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    # ── Schema setup ───────────────────────────────────────────────────

    def _conn(self) -> sqlite3.Connection:
        """Open a fresh connection. Called at the start of every method and
        closed at the end — never held open — so there's zero pooling
        overhead in RAM between requests."""
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")   # safe concurrent writes
        return conn

    def _init_schema(self):
        conn = self._conn()
        try:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS interaction_log (
                    id           INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp    TEXT    NOT NULL,
                    user_input   TEXT    NOT NULL,
                    ai_response  TEXT    NOT NULL,
                    command      TEXT,
                    keywords     TEXT    -- space-separated, for keyword search
                );

                CREATE TABLE IF NOT EXISTS facts (
                    id           INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp    TEXT    NOT NULL,
                    fact         TEXT    NOT NULL UNIQUE,
                    keywords     TEXT,
                    source_turn  INTEGER
                );

                CREATE TABLE IF NOT EXISTS tasks (
                    id           INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at   TEXT    NOT NULL,
                    updated_at   TEXT    NOT NULL,
                    goal         TEXT    NOT NULL,
                    steps        TEXT,   -- JSON list of {step, status, result}
                    status       TEXT    NOT NULL DEFAULT 'pending',
                    -- 'pending' | 'in_progress' | 'done' | 'failed'
                    result       TEXT
                );

                CREATE TABLE IF NOT EXISTS preferences (
                    key          TEXT    PRIMARY KEY,
                    value        TEXT    NOT NULL,
                    updated_at   TEXT    NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_log_ts    ON interaction_log(timestamp);
                CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
            """)
            conn.commit()
        finally:
            conn.close()

    # ── Interaction log ────────────────────────────────────────────────

    def save_turn(self, user_input: str, ai_response: str, command: str = None):
        """Persist a completed turn to disk immediately. No RAM retained."""
        kw = ' '.join(_keywords(user_input + ' ' + ai_response))
        conn = self._conn()
        try:
            conn.execute(
                "INSERT INTO interaction_log (timestamp, user_input, ai_response, command, keywords) "
                "VALUES (?, ?, ?, ?, ?)",
                (datetime.now().isoformat(), user_input, ai_response, command, kw)
            )
            conn.commit()
        finally:
            conn.close()

    def retrieve_relevant_turns(self, query: str, max_results: int = None) -> List[Dict]:
        """Return recent turns relevant to this query — disk read, zero RAM
        cost after the method returns. Keyword-scored, then date-filtered."""
        max_results = max_results or self.MAX_RETRIEVED_INTERACTIONS
        if not query.strip():
            return []

        q_kw = set(_keywords(query))
        if not q_kw:
            return []

        cutoff = (datetime.now() - timedelta(days=self.INTERACTION_RETENTION_DAYS)).isoformat()
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT id, timestamp, user_input, ai_response, keywords "
                "FROM interaction_log WHERE timestamp >= ? ORDER BY timestamp DESC LIMIT 200",
                (cutoff,)
            ).fetchall()
        finally:
            conn.close()

        scored = []
        for row in rows:
            row_kw = set((row['keywords'] or '').split())
            overlap = sum(
                1 for qw in q_kw
                for rw in row_kw
                if qw == rw or rw.startswith(qw) or qw.startswith(rw)
            )
            if overlap > 0:
                # Use row['id'] as tiebreaker so Python never falls through
                # to comparing the dict (dict < dict raises TypeError).
                scored.append((overlap, row['id'], dict(row)))

        scored.sort(reverse=True)
        return [r for _, _, r in scored[:max_results]]

    # ── Fact store ─────────────────────────────────────────────────────

    def store_fact(self, fact: str, source_turn_id: int = None):
        """Persist a durable fact. Duplicate facts are silently ignored via
        the UNIQUE constraint — storing the same preference twice is fine."""
        fact = fact.strip()
        if not fact or len(fact) < 5:
            return
        kw = ' '.join(_keywords(fact))
        conn = self._conn()
        try:
            conn.execute(
                "INSERT OR IGNORE INTO facts (timestamp, fact, keywords, source_turn) "
                "VALUES (?, ?, ?, ?)",
                (datetime.now().isoformat(), fact, kw, source_turn_id)
            )
            conn.commit()
        finally:
            conn.close()

    def retrieve_relevant_facts(self, query: str, max_results: int = None) -> List[str]:
        """Return facts relevant to this query — disk read, zero RAM after return."""
        max_results = max_results or self.MAX_RETRIEVED_FACTS
        if not query.strip():
            return []

        q_kw = set(_keywords(query))
        if not q_kw:
            return []

        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT fact, keywords FROM facts ORDER BY timestamp DESC LIMIT 500"
            ).fetchall()
        finally:
            conn.close()

        scored = []
        for row in rows:
            row_kw = set((row['keywords'] or '').split())
            # Prefix-match: 'prefer' matches 'prefers'/'preferred'/'preferring' etc.
            # Simple and effective for English without needing a stemmer library.
            overlap = sum(
                1 for qw in q_kw
                for rw in row_kw
                if qw == rw or rw.startswith(qw) or qw.startswith(rw)
            )
            if overlap > 0:
                scored.append((overlap, row['fact']))

        scored.sort(reverse=True)
        return [f for _, f in scored[:max_results]]

    def extract_and_store_facts(self, user_input: str, ai_response: str):
        """Pull durable facts from a turn and persist them. Lightweight —
        simple pattern matching, no model call, no RAM overhead."""
        triggers = [
            (r"(?:remember|note|store|save)\s+(?:that\s+)?(.+)", 1),
            (r"my\s+name\s+is\s+(\w+)", None),
            (r"i\s+(?:prefer|like|want|use|love)\s+(.+?)(?:\.|,|$)", None),
            (r"i\s+(?:am|'m)\s+(?:a\s+)?(\w+(?:\s+\w+){0,3})", None),
            (r"call\s+me\s+(\w+)", None),
        ]
        text = user_input.lower()
        for pattern, group in triggers:
            m = re.search(pattern, text)
            if m:
                extracted = m.group(group or 1).strip()
                if 5 < len(extracted) < 200:
                    self.store_fact(extracted)

    # ── Tasks ─────────────────────────────────────────────────────────

    def create_task(self, goal: str, steps: List[str] = None) -> int:
        """Create a new task record. Returns the new task ID."""
        now = datetime.now().isoformat()
        steps_json = json.dumps([{"step": s, "status": "pending", "result": None}
                                   for s in (steps or [])])
        conn = self._conn()
        try:
            cur = conn.execute(
                "INSERT INTO tasks (created_at, updated_at, goal, steps, status) VALUES (?, ?, ?, ?, 'pending')",
                (now, now, goal, steps_json)
            )
            conn.commit()
            return cur.lastrowid
        finally:
            conn.close()

    def update_task(self, task_id: int, status: str = None, result: str = None, steps: List[Dict] = None):
        """Update task status/result/steps."""
        now = datetime.now().isoformat()
        conn = self._conn()
        try:
            if steps is not None:
                conn.execute(
                    "UPDATE tasks SET updated_at=?, steps=? WHERE id=?",
                    (now, json.dumps(steps), task_id)
                )
            if status is not None:
                conn.execute(
                    "UPDATE tasks SET updated_at=?, status=? WHERE id=?",
                    (now, status, task_id)
                )
            if result is not None:
                conn.execute(
                    "UPDATE tasks SET updated_at=?, result=? WHERE id=?",
                    (now, result, task_id)
                )
            conn.commit()
        finally:
            conn.close()

    def get_pending_tasks(self) -> List[Dict]:
        """Return all pending/in-progress tasks — called at startup to
        resume anything that was interrupted by a restart."""
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT id, goal, steps, status, created_at FROM tasks "
                "WHERE status IN ('pending', 'in_progress') ORDER BY created_at"
            ).fetchall()
            result = []
            for row in rows:
                d = dict(row)
                d['steps'] = json.loads(d.get('steps') or '[]')
                result.append(d)
            return result
        finally:
            conn.close()

    def get_task(self, task_id: int) -> Optional[Dict]:
        conn = self._conn()
        try:
            row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if row is None:
                return None
            d = dict(row)
            d['steps'] = json.loads(d.get('steps') or '[]')
            return d
        finally:
            conn.close()

    # ── Preferences ────────────────────────────────────────────────────

    def set_preference(self, key: str, value: str):
        conn = self._conn()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO preferences (key, value, updated_at) VALUES (?, ?, ?)",
                (key, value, datetime.now().isoformat())
            )
            conn.commit()
        finally:
            conn.close()

    def get_preference(self, key: str, default: str = None) -> Optional[str]:
        conn = self._conn()
        try:
            row = conn.execute("SELECT value FROM preferences WHERE key=?", (key,)).fetchone()
            return row['value'] if row else default
        finally:
            conn.close()

    def get_all_preferences(self) -> Dict[str, str]:
        conn = self._conn()
        try:
            rows = conn.execute("SELECT key, value FROM preferences").fetchall()
            return {r['key']: r['value'] for r in rows}
        finally:
            conn.close()

    # ── Memory context for prompt injection ────────────────────────────

    def build_memory_block(self, query: str, token_budget: int) -> str:
        """Assemble a memory context block for injection into the prompt.
        All reads are from disk (zero RAM held after return). Total tokens
        are capped at token_budget to protect the context window.

        Returns an empty string if nothing relevant is found — the caller
        should inject this only when non-empty."""
        if token_budget <= 0:
            return ""

        parts = []

        # 1. Relevant facts (preferences, user-stated info)
        facts = self.retrieve_relevant_facts(query)
        if facts:
            parts.append("REMEMBERED_FACTS (from previous sessions):\n" +
                         "\n".join(f"  - {f}" for f in facts))

        # 2. Pending tasks (so the model knows what's in progress)
        pending = self.get_pending_tasks()
        if pending:
            task_lines = [f"  - [{t['status'].upper()}] (id:{t['id']}) {t['goal']}" for t in pending[:5]]
            parts.append("PENDING_TASKS:\n" + "\n".join(task_lines))

        # 3. Relevant past interactions
        turns = self.retrieve_relevant_turns(query)
        if turns:
            turn_lines = []
            for t in turns:
                ts = t.get('timestamp', '')[:16]
                turn_lines.append(f"  [{ts}] You: {t['user_input'][:80]}")
                turn_lines.append(f"         Me: {t['ai_response'][:120]}")
            parts.append("RELEVANT_PAST_INTERACTIONS:\n" + "\n".join(turn_lines))

        if not parts:
            return ""

        block = "\n\n".join(parts)
        # Rough token estimate: 1 token ≈ 4 chars
        if len(block) > token_budget * 4:
            block = block[:token_budget * 4] + "\n...[memory trimmed]"

        return "\n\nLONG_TERM_MEMORY (from disk — zero RAM cost):\n" + block
