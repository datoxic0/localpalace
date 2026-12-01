"""Chat orchestration: conversation history → Ollama → store → memory filing."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Optional

from .ollama_client import OllamaClient, OllamaError, ChatMessage, pick_chat_model
from .store import Store, Conversation, Message
from .memory import Memory, _guess_room, DEFAULT_EMBED_MODEL


@dataclass
class ChatTurn:
    user: str
    assistant: str
    used_llm: bool
    model: Optional[str]
    filed: bool = False
    room: Optional[str] = None


class Chat:
    def __init__(self, store: Store, ollama: OllamaClient, default_wing: str = "default"):
        self.store = store
        self.ollama = ollama
        self.default_wing = default_wing
        self.memory = Memory(store, ollama)

    # ── conversation lifecycle ─────────────────────────────────────

    def new_conversation(self, title: str = "") -> Conversation:
        return self.store.create_conversation(title)

    def start(self, title: str = "") -> Conversation:
        if title:
            return self.store.create_conversation(title)
        return self.new_conversation()

    def get_or_create_conversation(self, conversation_id: Optional[int] = None,
                                   title: Optional[str] = None) -> Conversation:
        if conversation_id is None:
            convs = self.store.list_conversations(limit=20)
            if not convs:
                print("No conversations found.")
                return Conversation(id=-1, title="", created_at=0, updated_at=0)
            print("Conversations:")
            for i, c in enumerate(convs, 1):
                print(f"  {i}. id={c.id} title='{c.title}'")
            sel = input("Select conversation number: ")
            try:
                idx = int(sel) - 1
                if idx < 0 or idx >= len(convs):
                    raise IndexError
                return convs[idx]
            except (ValueError, IndexError):
                print("Invalid selection.")
                return Conversation(id=-1, title="", created_at=0, updated_at=0)
        else:
            convo = self.store.get_conversation(conversation_id)
            if convo is None:
                print(f"No conversation with id={conversation_id}")
                return Conversation(id=-1, title="", created_at=0, updated_at=0)
            if title:
                self.store.update_conversation(conversation_id, title=title)
            return convo

    # ── send + stream response ───────────────────────────────────

    def send(self, conversation_id: int, user_text: str,
             model: Optional[str] = None, num_ctx: Optional[int] = None,
             stream: bool = False,
             wing: Optional[str] = None) -> ChatTurn:
        """Persist user message, call Ollama, persist assistant reply, mine memory.

        Returns the turn. On failure the user message is still persisted (verbatim
        history) and the error is raised — never silently swallow.
        """
        wing = wing or self.default_wing

        # ── resolve model ──────────────────────────────────────────
        if model is None:
            if self.ollama is None:
                raise OllamaError(
                    "No model specified and Ollama is not available. "
                    "Pass --model or start Ollama."
                )
            tags = self.ollama.tags()
            default = pick_chat_model(tags)
            if default is None:
                raise OllamaError(
                    "No Ollama models found. Run: ollama pull <model>"
                )
            model = default.name
        else:
            if self.ollama is not None:
                tags = self.ollama.tags()
                model_names = {t.name for t in tags}
                chosen = None
                for tn in tags:
                    if tn.name == model or tn.name.lower() == model.lower():
                        chosen = tn.name
                        break
                if chosen is None:
                    raise OllamaError(
                        f"Model '{model}' not found in Ollama. Available models: "
                        f"{', '.join(model_names) if model_names else '(none)'}"
                    )
                model = chosen

        # ── persist user message ───────────────────────────────────
        user_msg = self.store.add_message(
            conversation_id=conversation_id,
            role="user",
            content=user_text,
            embedding=None,
            model=model,
        )

        # ── build history (current user message included) ──────────
        history = self.store.list_messages(conversation_id, limit=200)
        msgs = [ChatMessage(r.role, r.content) for r in history]

        # ── call Ollama ────────────────────────────────────────────
        assistant_model = model
        resp = self.ollama.chat(
            model=model,
            messages=msgs,
            stream=stream,
            temperature=0.1,
            num_ctx=num_ctx,
        )

        if stream:
            assistant_text = ""
            for chunk in resp:
                if chunk.content:
                    assistant_text += chunk.content
                assistant_model = chunk.model or model
            if not assistant_text:
                raise OllamaError("Empty response from Ollama (streamed)")
        else:
            assistant_text = resp.content
            assistant_model = resp.model or model

        # ── persist assistant reply ────────────────────────────────
        assistant_msg = self.store.add_message(
            conversation_id=conversation_id,
            role="assistant",
            content=assistant_text,
            embedding=None,
            model=assistant_model,
        )

        # ── file both messages into the palace ─────────────────────
        filed = False
        room: Optional[str] = None
        try:
            user_room = self.memory.classify_room_llm(model, user_text, wing)
            self.memory.file_message(user_msg, wing, user_room)
            self.memory.file_message(assistant_msg, wing, user_room)
            filed = True
            room = user_room
        except OllamaError:
            # degrade gracefully: history is still persisted verbatim
            pass

        # ── embed into the palace so semantic search has vectors ────
        # Best-effort: embed_and_store swallows OllamaError, and anything
        # else must never break an already-successful chat turn.
        for m in (user_msg, assistant_msg):
            try:
                self.memory.embed_and_store(m.id, DEFAULT_EMBED_MODEL)
            except Exception:
                pass

        return ChatTurn(
            user=user_text,
            assistant=assistant_text,
            used_llm=True,
            model=assistant_model,
            filed=filed,
            room=room,
        )

    def echo(self, conversation_id: int, user_text: str,
             wing: Optional[str] = None) -> ChatTurn:
        """Persist user + echo reply without Ollama, and file into the palace.

        Used by --no-llm mode so the turn is still stored and retrievable.
        """
        wing = wing or self.default_wing
        user_msg = self.store.add_message(
            conversation_id=conversation_id,
            role="user",
            content=user_text,
            embedding=None,
            model=None,
        )
        assistant_msg = self.store.add_message(
            conversation_id=conversation_id,
            role="assistant",
            content=user_text,
            embedding=None,
            model=None,
        )

        room = _guess_room(user_text)
        try:
            self.memory.file_message(user_msg, wing, room)
            self.memory.file_message(assistant_msg, wing, room)
            filed = True
        except Exception:
            filed = False

        return ChatTurn(
            user=user_text,
            assistant=user_text,
            used_llm=False,
            model=None,
            filed=filed,
            room=room,
        )

    # ── context assembly for Ollama ───────────────────────────────

    def build_context(self, conversation_id: int, max_messages: int = 40) -> list[ChatMessage]:
        """Assemble message history from stored conversation (verbatim)."""
        msgs = self.store.list_messages(conversation_id, limit=max_messages)
        return [ChatMessage(m.role, m.content) for m in msgs]


def search(store: Store, ollama: OllamaClient, query: str,
           wing: Optional[str] = None, room: Optional[str] = None,
           limit: int = 10, semantic: bool = True) -> list[Message]:
    """Search the palace for a query.

    Returns matching messages (content + score).
    """
    results: list[Message] = []
    if semantic and ollama:
        try:
            q_vec = ollama.embed("mimo-embed", query)
            hits = store.search_semantic(q_vec, limit=limit)
            for mid, content, sim in hits:
                msg = store.get_message(mid)
                if msg:
                    results.append(msg)
        except OllamaError:
            pass

    if not results:
        fts = store.search_fts(query, limit=limit)
        for mid, content, _ in fts:
            msg = store.get_message(mid)
            if msg:
                results.append(msg)

    return results
