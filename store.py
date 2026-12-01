"""SQLite storage with FTS5 keyword search + semantic (embedding) search.

Schema:
  conversations(id INTEGER PRIMARY KEY, title TEXT, created_at REAL, updated_at REAL)
  messages(id INTEGER PRIMARY KEY, conversation_id INTEGER, role TEXT, content TEXT, created_at REAL,
           embedding BLOB, model TEXT)
  wings(id INTEGER PRIMARY KEY, name TEXT UNIQUE, created_at REAL)
  rooms(id INTEGER PRIMARY KEY, wing_id INTEGER, name TEXT, created_at REAL)
  drawers(id INTEGER PRIMARY KEY, room_id INTEGER, message_id INTEGER, created_at REAL)
  embeddings(message_id INTEGER PRIMARY KEY, vector BLOB)  -- raw float32 bytes

FTS5 virtual tables:
  messages_fts(message_id, content) tokenize=porter
  conversations_fts(conversation_id, title, content)

All writes are transactional. Reads are fast via FTS5 + vector similarity.
"""

from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import struct
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Optional


SCHEMA = """
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA temp_store = MEMORY;

CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'system')),
    content TEXT NOT NULL,
    created_at REAL NOT NULL,
    embedding BLOB,
    model TEXT
);

CREATE TABLE IF NOT EXISTS wings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT UNIQUE NOT NULL,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS rooms (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    wing_id INTEGER NOT NULL REFERENCES wings(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS drawers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id INTEGER NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS embeddings (
    message_id INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
    vector BLOB NOT NULL
);

-- FTS5 tables for keyword search
CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
    message_id UNINDEXED,
    content,
    tokenize = 'porter'
);

CREATE VIRTUAL TABLE IF NOT EXISTS conversations_fts USING fts5(
    conversation_id UNINDEXED,
    title,
    content,
    tokenize = 'porter'
);

-- Triggers to keep FTS5 in sync
CREATE TRIGGER IF NOT EXISTS messages_ai AFTER INSERT ON messages BEGIN
    INSERT INTO messages_fts (message_id, content) VALUES (new.id, new.content);
END;

CREATE TRIGGER IF NOT EXISTS messages_ad AFTER DELETE ON messages BEGIN
    DELETE FROM messages_fts WHERE message_id = old.id;
END;

CREATE TRIGGER IF NOT EXISTS conversations_ai AFTER INSERT ON conversations BEGIN
    INSERT INTO conversations_fts (conversation_id, title, content) VALUES (new.id, new.title, '');
END;

CREATE TRIGGER IF NOT EXISTS conversations_ad AFTER DELETE ON conversations BEGIN
    DELETE FROM conversations_fts WHERE conversation_id = old.id;
END;

-- Indexes for common queries
CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id);
CREATE INDEX IF NOT EXISTS idx_messages_created ON messages(created_at);
CREATE INDEX IF NOT EXISTS idx_rooms_wing ON rooms(wing_id);
CREATE INDEX IF NOT EXISTS idx_drawers_room ON drawers(room_id);
CREATE INDEX IF NOT EXISTS idx_drawers_message ON drawers(message_id);
-- Idempotent filing: a message may be filed once per room drawer.
CREATE UNIQUE INDEX IF NOT EXISTS idx_drawers_unique ON drawers(room_id, message_id);
"""


def _vector_to_blob(vec: list[float]) -> bytes:
    """Pack list of floats as little-endian float32 bytes."""
    return struct.pack(f"<{len(vec)}f", *vec)


def _blob_to_vector(blob: bytes) -> list[float]:
    """Unpack float32 bytes to list of floats."""
    n = len(blob) // 4
    return list(struct.unpack(f"<{n}f", blob))


def cosine_similarity(a: list[float], b: list[float]) -> float:
    """Cosine similarity between two float vectors."""
    if len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(x * x for x in b))
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


@dataclass
class Conversation:
    id: int
    title: str
    created_at: float
    updated_at: float


@dataclass
class Message:
    id: int
    conversation_id: int
    role: str
    content: str
    created_at: float
    embedding: Optional[list[float]]
    model: Optional[str]


@dataclass
class Wing:
    id: int
    name: str
    created_at: float


@dataclass
class Room:
    id: int
    wing_id: int
    name: str
    created_at: float


@dataclass
class Drawer:
    id: int
    room_id: int
    message_id: int
    created_at: float


class Store:
    def __init__(self, db_path: str):
        self.db_path = Path(db_path).expanduser().resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn: Optional[sqlite3.Connection] = None
        self._lock = threading.RLock()
        self._init()

    def _init(self) -> None:
        with self._lock:
            conn = self._get_conn()
            conn.executescript(SCHEMA)
            conn.commit()

    def _get_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
        return self._conn

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = self._get_conn()
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def close(self) -> None:
        with self._lock:
            if self._conn:
                self._conn.close()
                self._conn = None

    # ── conversations ──────────────────────────────────────────────

    def create_conversation(self, title: str = "") -> Conversation:
        now = time.time()
        with self._tx() as conn:
            cur = conn.execute(
                "INSERT INTO conversations (title, created_at, updated_at) VALUES (?, ?, ?)",
                (title, now, now),
            )
            cid = cur.lastrowid
        return Conversation(id=cid, title=title, created_at=now, updated_at=now)

    def get_conversation(self, cid: int) -> Optional[Conversation]:
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM conversations WHERE id = ?", (cid,)).fetchone()
        if row:
            return Conversation(id=row["id"], title=row["title"], created_at=row["created_at"], updated_at=row["updated_at"])
        return None

    def list_conversations(self, limit: int = 50, offset: int = 0) -> list[Conversation]:
        with self._tx() as conn:
            rows = conn.execute(
                "SELECT * FROM conversations ORDER BY updated_at DESC LIMIT ? OFFSET ?",
                (limit, offset),
            ).fetchall()
        return [Conversation(id=r["id"], title=r["title"], created_at=r["created_at"], updated_at=r["updated_at"]) for r in rows]

    def update_conversation(self, cid: int, title: Optional[str] = None) -> bool:
        now = time.time()
        with self._tx() as conn:
            if title is not None:
                cur = conn.execute(
                    "UPDATE conversations SET title = ?, updated_at = ? WHERE id = ?",
                    (title, now, cid),
                )
            else:
                cur = conn.execute(
                    "UPDATE conversations SET updated_at = ? WHERE id = ?",
                    (now, cid),
                )
            return cur.rowcount > 0

    def delete_conversation(self, cid: int) -> bool:
        with self._tx() as conn:
            cur = conn.execute("DELETE FROM conversations WHERE id = ?", (cid,))
            return cur.rowcount > 0

    # ── messages ──────────────────────────────────────────────────

    def add_message(self, conversation_id: int, role: str, content: str,
                    embedding: Optional[list[float]] = None, model: Optional[str] = None) -> Message:
        now = time.time()
        with self._tx() as conn:
            cur = conn.execute(
                "INSERT INTO messages (conversation_id, role, content, created_at, embedding, model) VALUES (?, ?, ?, ?, ?, ?)",
                (conversation_id, role, content, now, _vector_to_blob(embedding) if embedding else None, model),
            )
            mid = cur.lastrowid
            if embedding:
                conn.execute(
                    "INSERT INTO embeddings (message_id, vector) VALUES (?, ?)",
                    (mid, _vector_to_blob(embedding)),
                )
        return Message(id=mid, conversation_id=conversation_id, role=role, content=content,
                       created_at=now, embedding=embedding, model=model)

    def get_message(self, mid: int) -> Optional[Message]:
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM messages WHERE id = ?", (mid,)).fetchone()
        if row:
            emb_blob = row["embedding"]
            return Message(
                id=row["id"],
                conversation_id=row["conversation_id"],
                role=row["role"],
                content=row["content"],
                created_at=row["created_at"],
                embedding=_blob_to_vector(emb_blob) if emb_blob else None,
                model=row["model"],
            )
        return None

    def list_messages(self, conversation_id: int, limit: int = 100, offset: int = 0) -> list[Message]:
        with self._tx() as conn:
            rows = conn.execute(
                "SELECT * FROM messages WHERE conversation_id = ? ORDER BY created_at ASC LIMIT ? OFFSET ?",
                (conversation_id, limit, offset),
            ).fetchall()
        return [
            Message(
                id=row["id"],
                conversation_id=row["conversation_id"],
                role=row["role"],
                content=row["content"],
                created_at=row["created_at"],
                embedding=_blob_to_vector(row["embedding"]) if row["embedding"] else None,
                model=row["model"],
            )
            for row in rows
        ]

    def get_message_embedding(self, mid: int) -> Optional[list[float]]:
        with self._tx() as conn:
            row = conn.execute("SELECT vector FROM embeddings WHERE message_id = ?", (mid,)).fetchone()
        if row and row["vector"]:
            return _blob_to_vector(row["vector"])
        return None

    # ── wings / rooms / drawers (MemPalace-style structure) ───────

    def create_wing(self, name: str) -> Wing:
        now = time.time()
        with self._tx() as conn:
            cur = conn.execute("INSERT INTO wings (name, created_at) VALUES (?, ?)", (name, now))
            wid = cur.lastrowid
        return Wing(id=wid, name=name, created_at=now)

    def get_wing(self, name: str) -> Optional[Wing]:
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM wings WHERE name = ?", (name,)).fetchone()
        if row:
            return Wing(id=row["id"], name=row["name"], created_at=row["created_at"])
        return None

    def get_or_create_wing(self, name: str) -> Wing:
        w = self.get_wing(name)
        if w:
            return w
        return self.create_wing(name)

    def list_wings(self) -> list[Wing]:
        with self._tx() as conn:
            rows = conn.execute("SELECT * FROM wings ORDER BY name").fetchall()
        return [Wing(id=r["id"], name=r["name"], created_at=r["created_at"]) for r in rows]

    def create_room(self, wing_id: int, name: str) -> Room:
        now = time.time()
        with self._tx() as conn:
            cur = conn.execute("INSERT INTO rooms (wing_id, name, created_at) VALUES (?, ?, ?)", (wing_id, name, now))
            rid = cur.lastrowid
        return Room(id=rid, wing_id=wing_id, name=name, created_at=now)

    def get_room(self, wing_id: int, name: str) -> Optional[Room]:
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM rooms WHERE wing_id = ? AND name = ?", (wing_id, name)).fetchone()
        if row:
            return Room(id=row["id"], wing_id=row["wing_id"], name=row["name"], created_at=row["created_at"])
        return None

    def get_or_create_room(self, wing_name: str, room_name: str) -> Room:
        wing = self.get_or_create_wing(wing_name)
        room = self.get_room(wing.id, room_name)
        if room:
            return room
        return self.create_room(wing.id, room_name)

    def list_rooms(self, wing_id: Optional[int] = None) -> list[Room]:
        with self._tx() as conn:
            if wing_id:
                rows = conn.execute("SELECT * FROM rooms WHERE wing_id = ? ORDER BY name", (wing_id,)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM rooms ORDER BY wing_id, name").fetchall()
        return [Room(id=r["id"], wing_id=r["wing_id"], name=r["name"], created_at=r["created_at"]) for r in rows]

    def drawer_exists(self, room_id: int, message_id: int) -> bool:
        """True if a message is already filed in a room drawer."""
        with self._tx() as conn:
            row = conn.execute(
                "SELECT 1 FROM drawers WHERE room_id = ? AND message_id = ?",
                (room_id, message_id),
            ).fetchone()
        return row is not None

    def add_drawer(self, room_id: int, message_id: int) -> Drawer:
        """File a message in a room drawer. Idempotent: refiling the same
        (room, message) pair returns the existing drawer instead of duplicating it."""
        now = time.time()
        with self._tx() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO drawers (room_id, message_id, created_at) VALUES (?, ?, ?)",
                (room_id, message_id, now),
            )
            row = conn.execute(
                "SELECT id, created_at FROM drawers WHERE room_id = ? AND message_id = ?",
                (room_id, message_id),
            ).fetchone()
        return Drawer(id=row["id"], room_id=room_id, message_id=message_id, created_at=row["created_at"])

    def store_embedding(self, message_id: int, vector: list[float]) -> None:
        """Persist an embedding vector for a message (message row + embeddings table)."""
        blob = _vector_to_blob(vector)
        with self._tx() as conn:
            conn.execute("UPDATE messages SET embedding = ? WHERE id = ?", (blob, message_id))
            conn.execute(
                "INSERT OR REPLACE INTO embeddings (message_id, vector) VALUES (?, ?)",
                (message_id, blob),
            )

    def message_locations(self, mid: int) -> list[tuple[str, str]]:
        """Return (wing, room) pairs for every drawer containing a message."""
        with self._tx() as conn:
            rows = conn.execute(
                """
                SELECT w.name AS wing, r.name AS room
                FROM drawers d
                JOIN rooms r ON r.id = d.room_id
                JOIN wings w ON w.id = r.wing_id
                WHERE d.message_id = ?
                ORDER BY w.name, r.name
                """,
                (mid,),
            ).fetchall()
        return [(row["wing"], row["room"]) for row in rows]

    def list_drawer_messages(self, room_id: int, limit: int = 100) -> list[Message]:
        with self._tx() as conn:
            rows = conn.execute(
                """
                SELECT m.* FROM messages m
                JOIN drawers d ON d.message_id = m.id
                WHERE d.room_id = ?
                ORDER BY d.created_at DESC
                LIMIT ?
                """,
                (room_id, limit),
            ).fetchall()
        return [
            Message(
                id=row["id"],
                conversation_id=row["conversation_id"],
                role=row["role"],
                content=row["content"],
                created_at=row["created_at"],
                embedding=_blob_to_vector(row["embedding"]) if row["embedding"] else None,
                model=row["model"],
            )
            for row in rows
        ]

    # ── search ────────────────────────────────────────────────────

    def search_fts(self, query: str, limit: int = 20) -> list[tuple[int, str, float]]:
        """Keyword search via FTS5. Returns (message_id, content, rank).

        If the FTS5 query cannot be parsed (unbalanced quotes, unsupported
        operators), falls back to a LIKE match so a bad query never crashes
        the search.
        """
        terms = [t for t in re.split(r"\s+", query.strip()) if t]
        fts_query = " AND ".join(terms) if terms else query
        try:
            with self._tx() as conn:
                rows = conn.execute(
                    """
                    SELECT m.id, m.content, bm25(messages_fts) AS rank
                    FROM messages_fts
                    JOIN messages m ON m.id = messages_fts.message_id
                    WHERE messages_fts MATCH ?
                    ORDER BY rank
                    LIMIT ?
                    """,
                    (fts_query, limit),
                ).fetchall()
            return [(r["id"], r["content"], r["rank"]) for r in rows]
        except sqlite3.OperationalError:
            # FTS5 could not parse the query: fall back to a literal LIKE match.
            escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            with self._tx() as conn:
                rows = conn.execute(
                    """
                    SELECT m.id, m.content, 0.0 AS rank
                    FROM messages m
                    WHERE m.content LIKE ? ESCAPE '\\'
                    ORDER BY m.created_at DESC
                    LIMIT ?
                    """,
                    (f"%{escaped}%", limit),
                ).fetchall()
            return [(r["id"], r["content"], r["rank"]) for r in rows]

    def search_semantic(self, query_embedding: list[float], limit: int = 20,
                        threshold: float = 0.0) -> list[tuple[int, str, float]]:
        """Semantic search via cosine similarity on stored embeddings.

        Returns (message_id, content, similarity) sorted by similarity desc.
        """
        # Load all embeddings (for small-to-medium datasets this is fine;
        # for larger we'd use a vector index or HNSW)
        with self._tx() as conn:
            rows = conn.execute("SELECT message_id, vector FROM embeddings").fetchall()

        results: list[tuple[int, str, float]] = []
        for row in rows:
            vec = _blob_to_vector(row["vector"])
            sim = cosine_similarity(query_embedding, vec)
            if sim >= threshold:
                msg = self.get_message(row["message_id"])
                if msg:
                    results.append((msg.id, msg.content, sim))

        results.sort(key=lambda x: x[2], reverse=True)
        return results[:limit]

    def hybrid_search(self, query: str, query_embedding: list[float],
                      limit: int = 20, fts_weight: float = 0.5, sem_weight: float = 0.5) -> list[tuple[int, str, float]]:
        """Combine FTS5 keyword search and semantic search with weighted scores.

        Returns (message_id, content, combined_score).
        """
        fts_results = self.search_fts(query, limit * 3)
        sem_results = self.search_semantic(query_embedding, limit * 3)

        # Normalize scores to 0-1 range
        fts_scores = {}
        if fts_results:
            min_rank = min(r[2] for r in fts_results)
            max_rank = max(r[2] for r in fts_results)
            rank_range = max_rank - min_rank if max_rank != min_rank else 1.0
            for mid, content, rank in fts_results:
                # bm25 lower is better -> invert
                norm = 1.0 - (rank - min_rank) / rank_range
                fts_scores[mid] = (content, norm)

        sem_scores = {}
        if sem_results:
            for mid, content, sim in sem_results:
                sem_scores[mid] = (content, sim)

        # Combine
        all_ids = set(fts_scores.keys()) | set(sem_scores.keys())
        combined = []
        for mid in all_ids:
            fts_content, fts_norm = fts_scores.get(mid, ("", 0.0))
            sem_content, sem_norm = sem_scores.get(mid, ("", 0.0))
            content = fts_content or sem_content
            score = fts_weight * fts_norm + sem_weight * sem_norm
            combined.append((mid, content, score))

        combined.sort(key=lambda x: x[2], reverse=True)
        return combined[:limit]


def open_store(path: Optional[str] = None) -> Store:
    """Convenience: open a store at the default location.

    The path may be overridden with the LOCALPALACE_DB environment variable,
    which keeps tests and portable installs out of the user data directory.
    """
    if path is None:
        path = os.environ.get("LOCALPALACE_DB", "~/.localpalace/localpalace.db")
    return Store(path)