"""Memory layer: wings, rooms, drawers, and conversation archiving.

The palace metaphor (from MemPalace):
  - Wings = people or projects
  - Rooms = topics within a wing
  - Drawers = individual verbatim messages filed in a room

This module handles:
  1. Filing a message into a room (creating wing/room/drawer on demand)
  2. Mining a conversation: auto-classify messages into rooms
  3. Retrieval scoped by wing/room
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Optional

from .ollama_client import OllamaClient, OllamaError, ChatMessage
from .store import Store, Message, Room, Wing, Drawer

# Default embedding model for semantic search / memory filing.
# The previous value ("mimo-embed") does not exist in the Ollama library, so
# every embed call failed and semantic search silently degraded to keyword FTS.
# nomic-embed-text (274 MB) is pulled and verified on this machine.
DEFAULT_EMBED_MODEL = "nomic-embed-text"


# Simple heuristic room names when no LLM classification is requested
_INSTANT_ROOMS = {
    "question": "questions",
    "request": "requests",
    "code": "code",
    "error": "errors",
    "plan": "plans",
    "idea": "ideas",
    "decision": "decisions",
}


def _guess_room(content: str) -> str:
    """Heuristic room name from message content. Fast, no LLM."""
    lowered = content.lower()
    for key, room in _INSTANT_ROOMS.items():
        if key in lowered:
            return room
    return "general"


@dataclass
class MineResult:
    filed: int
    skipped: int
    duplicates: int
    wings: list[str]
    rooms: list[str]


class Memory:
    def __init__(self, store: Store, ollama: Optional[OllamaClient] = None):
        self.store = store
        self.ollama = ollama

    # ── filing ────────────────────────────────────────────────────

    def file_message(self, message: Message, wing: str, room: str) -> Drawer:
        """File a message into a wing/room drawer."""
        room_obj = self.store.get_or_create_room(wing, room)
        return self.store.add_drawer(room_obj.id, message.id)

    def file_conversation(self, conversation_id: int, wing: str,
                          room_override: Optional[str] = None,
                          use_llm: bool = False,
                          model: Optional[str] = None) -> MineResult:
        """File every message in a conversation into the palace.

        If room_override is given, all messages go to that room.
        Otherwise each message is classified by a fast heuristic, or by an
        Ollama model when use_llm is set (falls back to the heuristic on any
        failure). Refiling is idempotent: already-filed (room, message)
        pairs are counted as duplicates instead of creating duplicate drawers.
        """
        messages = self.store.list_messages(conversation_id, limit=10000)
        filed = 0
        skipped = 0
        duplicates = 0
        wings: set[str] = set()
        rooms: set[str] = set()

        for msg in messages:
            if not msg.content.strip():
                skipped += 1
                continue
            if room_override:
                room = room_override
            elif use_llm and self.ollama and model:
                room = self.classify_room_llm(model, msg.content, wing)
            else:
                room = _guess_room(msg.content)
            room_obj = self.store.get_or_create_room(wing, room)
            if self.store.drawer_exists(room_obj.id, msg.id):
                duplicates += 1
                continue
            self.file_message(msg, wing, room)
            wings.add(wing)
            rooms.add(room)
            filed += 1

        return MineResult(filed=filed, skipped=skipped, duplicates=duplicates,
                          wings=sorted(wings), rooms=sorted(rooms))

    # ── LLM-assisted room classification ─────────────────────────

    def classify_room_llm(self, model: str, content: str,
                          wing: str, num_ctx: Optional[int] = None) -> str:
        """Ask an Ollama model to classify a message into a room name.

        Falls back to heuristic if Ollama is unavailable or returns invalid JSON.
        """
        if not self.ollama:
            return _guess_room(content)

        system = (
            "You classify text into a short room name (1-3 words, lowercase, "
            "hyphenated). Return JSON only: {\"room\": \"<name>\"}."
        )
        user = f"Wing: {wing}\n\nText:\n{content[:2000]}"

        try:
            resp = self.ollama.chat(
                model=model,
                messages=[ChatMessage("system", system), ChatMessage("user", user)],
                temperature=0.0,
                num_ctx=num_ctx,
                format_json=True,
                think=False,
            )
            if isinstance(resp, list) or not hasattr(resp, "content"):
                return _guess_room(content)
            import json
            data = json.loads(resp.content)
            room = str(data.get("room", "")).strip().lower()
            # Sanitize room name
            room = re.sub(r"[^a-z0-9\- ]", "", room).strip().replace(" ", "-")
            return room or _guess_room(content)
        except (OllamaError, ValueError, KeyError):
            return _guess_room(content)

    # ── retrieval ─────────────────────────────────────────────────

    def recall_wing(self, wing: str, limit: int = 50) -> list[tuple[Room, list[Message]]]:
        """Return all rooms in a wing with their most recent messages."""
        w = self.store.get_wing(wing)
        if not w:
            return []
        rooms = self.store.list_rooms(w.id)
        out = []
        for room in rooms:
            msgs = self.store.list_drawer_messages(room.id, limit=limit)
            out.append((room, msgs))
        return out

    def recall_room(self, wing: str, room: str, limit: int = 50) -> list[Message]:
        w = self.store.get_wing(wing)
        if not w:
            return []
        r = self.store.get_room(w.id, room)
        if not r:
            return []
        return self.store.list_drawer_messages(r.id, limit=limit)

    def list_palace(self) -> list[tuple[Wing, list[Room]]]:
        """Return the full palace structure: wings with their rooms."""
        wings = self.store.list_wings()
        out = []
        for w in wings:
            rooms = self.store.list_rooms(w.id)
            out.append((w, rooms))
        return out

    # ── scoped retrieval ───────────────────────────────────────────

    def _in_scope(self, mid: int, wing: Optional[str], room: Optional[str]) -> bool:
        """True if a message is filed in the requested wing/room scope."""
        if wing is None and room is None:
            return True
        for loc_wing, loc_room in self.store.message_locations(mid):
            if wing is not None and loc_wing != wing:
                continue
            if room is not None and loc_room != room:
                continue
            return True
        return False

    def search_palace(self, query: str,
                      wing: Optional[str] = None,
                      room: Optional[str] = None,
                      limit: int = 10,
                      semantic: bool = True,
                      embed_model: str = DEFAULT_EMBED_MODEL) -> list[tuple[Message, float]]:
        """Search the palace, optionally scoped to a wing and/or room.

        Semantic search (embedding cosine similarity) runs first; keyword
        FTS5 fills in when semantic returns nothing or is unavailable.
        Returns (message, score) pairs, score desc. FTS hits carry score 0.0.
        """
        results: list[tuple[Message, float]] = []
        seen: set[int] = set()

        if semantic and self.ollama:
            try:
                q_vec = self.ollama.embed(embed_model, query)
                hits = self.store.search_semantic(q_vec, limit=limit * 3)
                for mid, _content, sim in hits:
                    if mid in seen or not self._in_scope(mid, wing, room):
                        continue
                    msg = self.store.get_message(mid)
                    if msg:
                        seen.add(mid)
                        results.append((msg, float(sim)))
            except OllamaError:
                pass

        if len(results) < limit:
            fts = self.store.search_fts(query, limit=limit * 3)
            for mid, _content, _rank in fts:
                if len(results) >= limit:
                    break
                if mid in seen or not self._in_scope(mid, wing, room):
                    continue
                msg = self.store.get_message(mid)
                if msg:
                    seen.add(mid)
                    results.append((msg, 0.0))

        results.sort(key=lambda pair: pair[1], reverse=True)
        return results[:limit]

    # ── embedding ------------------------------------------------

    def embed_and_store(self, message_id: int, embedding_model: str) -> bool:
        """Compute an embedding for a stored message and persist it."""
        if not self.ollama:
            return False
        msg = self.store.get_message(message_id)
        if not msg or not msg.content.strip():
            return False
        try:
            vec = self.ollama.embed(embedding_model, msg.content)
        except OllamaError:
            return False
        self.store.store_embedding(message_id, vec)
        return True

    def backfill_embeddings(self, embedding_model: str, limit: int = 1000) -> int:
        """Compute embeddings for messages that lack them. Returns count embedded."""
        if not self.ollama:
            return 0
        with self.store._tx() as conn:
            rows = conn.execute(
                "SELECT id FROM messages WHERE embedding IS NULL AND content != '' LIMIT ?",
                (limit,),
            ).fetchall()
        count = 0
        for row in rows:
            if self.embed_and_store(row["id"], embedding_model):
                count += 1
        return count
