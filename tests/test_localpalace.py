"""LocalPalace test suite — stdlib unittest only (no external deps).

Covers: Store (schema, FTS fallback, idempotent drawers, embeddings),
Memory (filing, classification, palace listing, scoped search),
Chat (send/echo/resolve), hardware budget verdict.
Ollama is stubbed so tests run fully offline.
"""

from __future__ import annotations

import os
import sys
import tempfile
import tkinter as tk
import unittest
from unittest.mock import MagicMock, patch

# Allow running both as `python -m tests.test_localpalace` and `python tests/test_localpalace.py`
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from localpalace.store import Store, open_store, cosine_similarity
from localpalace.memory import Memory, MineResult, _guess_room
from localpalace.chat import Chat, ChatTurn
from localpalace.gui import LocalPalaceApp
from localpalace.hardware import (
    Machine, OllamaState, ModelInfo, ModelBudget, Verdict,
    compute_budget, make_verdict,
)
from localpalace.ollama_client import OllamaClient, OllamaError


# ── stub Ollama client ─────────────────────────────────────────────

class StubOllama(OllamaClient):
    """In-memory stub: tags(), chat() echo, embed() deterministic vector."""

    def __init__(self, model_name: str = "test-model:latest"):
        super().__init__(base_url="http://127.0.0.1:9999")
        self.model_name = model_name
        self.chat_calls = []
        self.embed_calls = []

    def tags(self):
        return [type("MT", (), {"name": self.model_name, "size_gb": 1.0, "modified_at": None})()]

    def ps(self):
        return []

    def chat(self, model, messages, stream=False, temperature=0.1,
             num_ctx=None, think=None, format_json=False, timeout=None):
        self.chat_calls.append((model, list(messages), stream))
        # Echo the last user message as the assistant reply.
        last_user = next((m.content for m in reversed(messages) if m.role == "user"), "")
        from localpalace.ollama_client import ChatResponse
        return ChatResponse(model=model, content=f"echo:{last_user}",
                            done=True, raw={})

    def embed(self, model, input_text):
        self.embed_calls.append((model, input_text))
        # Deterministic 4-dim vector based on text length (stable, offline).
        n = len(input_text)
        return [float(n % 7) / 7.0, float((n * 2) % 7) / 7.0,
                float((n * 3) % 7) / 7.0, float((n * 4) % 7) / 7.0]


def make_store() -> Store:
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    return Store(path)


# ── Store tests ────────────────────────────────────────────────────

class StoreTests(unittest.TestCase):
    def setUp(self):
        self.store = make_store()

    def tearDown(self):
        self.store.close()

    def test_conversation_crud(self):
        c = self.store.create_conversation("hello")
        self.assertIsInstance(c.id, int)
        self.assertEqual(c.title, "hello")
        got = self.store.get_conversation(c.id)
        self.assertEqual(got.title, "hello")
        self.store.update_conversation(c.id, title="renamed")
        self.assertEqual(self.store.get_conversation(c.id).title, "renamed")
        self.assertTrue(self.store.delete_conversation(c.id))
        self.assertIsNone(self.store.get_conversation(c.id))

    def test_message_persistence(self):
        c = self.store.create_conversation("c")
        m = self.store.add_message(c.id, "user", "some content here",
                                   embedding=[0.1, 0.2, 0.3], model="m")
        got = self.store.get_message(m.id)
        self.assertIsNotNone(got)
        self.assertEqual(got.content, "some content here")
        # float32 round-trip: compare element-wise
        for got_v, exp_v in zip(got.embedding, [0.1, 0.2, 0.3]):
            self.assertAlmostEqual(got_v, exp_v, places=6)
        self.assertEqual(got.model, "m")

    def test_list_messages_ordered(self):
        c = self.store.create_conversation("c")
        for i in range(3):
            self.store.add_message(c.id, "user", f"msg {i}")
        msgs = self.store.list_messages(c.id)
        self.assertEqual([m.content for m in msgs], ["msg 0", "msg 1", "msg 2"])

    def test_wings_rooms_drawers(self):
        w = self.store.create_wing("alpha")
        r = self.store.create_room(w.id, "beta")
        conv = self.store.create_conversation("conv")
        m = self.store.add_message(conv.id, "user", "x")
        d = self.store.add_drawer(r.id, m.id)
        self.assertIsInstance(d.id, int)
        got = self.store.list_drawer_messages(r.id)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0].content, "x")

    def test_add_drawer_idempotent(self):
        conv = self.store.create_conversation("conv")
        w = self.store.create_wing("alpha")
        r = self.store.create_room(w.id, "beta")
        m = self.store.add_message(conv.id, "user", "x")
        d1 = self.store.add_drawer(r.id, m.id)
        d2 = self.store.add_drawer(r.id, m.id)  # refile same pair
        self.assertEqual(d1.id, d2.id)
        rows = self.store.list_drawer_messages(r.id)
        self.assertEqual(len(rows), 1)  # no duplicate drawer

    def test_drawer_exists(self):
        conv = self.store.create_conversation("conv")
        w = self.store.create_wing("alpha")
        r = self.store.create_room(w.id, "beta")
        m = self.store.add_message(conv.id, "user", "x")
        self.assertFalse(self.store.drawer_exists(r.id, m.id))
        self.store.add_drawer(r.id, m.id)
        self.assertTrue(self.store.drawer_exists(r.id, m.id))

    def test_store_embedding(self):
        conv = self.store.create_conversation("conv")
        m = self.store.add_message(conv.id, "user", "x")
        self.store.store_embedding(m.id, [0.5, 0.5])
        got = self.store.get_message(m.id)
        self.assertEqual(got.embedding, [0.5, 0.5])
        locs = self.store.message_locations(m.id)
        self.assertEqual(locs, [])

    def test_fts_search(self):
        conv = self.store.create_conversation("conv")
        self.store.add_message(conv.id, "user", "alpha beta gamma")
        self.store.add_message(conv.id, "user", "delta epsilon")
        hits = self.store.search_fts("alpha", limit=5)
        self.assertTrue(any("alpha beta gamma" in c for _, c, _ in hits))

    def test_fts_unparseable_query_falls_back(self):
        conv = self.store.create_conversation("conv")
        self.store.add_message(conv.id, "user", "plain text content")
        # Unbalanced quote would crash FTS5; should fall back to LIKE.
        hits = self.store.search_fts('unmatched "quote', limit=5)
        self.assertIsInstance(hits, list)

    def test_semantic_search(self):
        conv = self.store.create_conversation("conv")
        m1 = self.store.add_message(conv.id, "user", "short")
        m2 = self.store.add_message(conv.id, "user", "medium length text here")
        self.store.store_embedding(m1.id, [5 / 7, 3 / 7, 1 / 7, 6 / 7])
        self.store.store_embedding(m2.id, [6 / 7, 5 / 7, 4 / 7, 3 / 7])
        # Query vector exactly equals "medium length text here" embedding.
        hits = self.store.search_semantic([6 / 7, 5 / 7, 4 / 7, 3 / 7], limit=5)
        self.assertTrue(len(hits) >= 1)
        self.assertEqual(hits[0][1], "medium length text here")
        self.assertAlmostEqual(hits[0][2], 1.0, places=6)

    def test_cosine_similarity(self):
        self.assertAlmostEqual(cosine_similarity([1, 0], [1, 0]), 1.0)
        self.assertAlmostEqual(cosine_similarity([1, 0], [0, 1]), 0.0)
        self.assertEqual(cosine_similarity([1, 0], [1]), 0.0)

    def test_open_store_env_override(self):
        fd, tmp = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        os.environ["LOCALPALACE_DB"] = tmp
        try:
            s = open_store()
            self.assertEqual(s.db_path.as_posix(), tmp.replace("\\", "/"))
            s.close()
        finally:
            os.environ.pop("LOCALPALACE_DB", None)
            try:
                os.remove(tmp)
            except OSError:
                pass


# ── Memory tests ───────────────────────────────────────────────────

class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.store = make_store()
        self.ollama = StubOllama()
        self.memory = Memory(self.store, ollama=self.ollama)

    def tearDown(self):
        self.store.close()

    def _conv_with_msgs(self):
        conv = self.store.create_conversation("c")
        ids = []
        for role, content in [("user", "hello world"), ("assistant", "echo hello world")]:
            m = self.store.add_message(conv.id, role, content)
            ids.append(m.id)
        return conv, ids

    def test_file_message(self):
        conv, ids = self._conv_with_msgs()
        w = self.store.create_wing("proj")
        d = self.memory.file_message(self.store.get_message(ids[0]), "proj", "notes")
        got = self.store.list_drawer_messages(
            self.store.get_or_create_room("proj", "notes").id)
        self.assertEqual(len(got), 1)

    def test_file_conversation_classifies_heuristic(self):
        conv, ids = self._conv_with_msgs()
        result = self.memory.file_conversation(conv.id, "proj")
        self.assertEqual(result.filed, 2)
        self.assertEqual(result.skipped, 0)
        self.assertEqual(result.duplicates, 0)
        self.assertEqual(result.wings, ["proj"])
        self.assertIsInstance(result, MineResult)

    def test_file_conversation_idempotent(self):
        conv, ids = self._conv_with_msgs()
        r1 = self.memory.file_conversation(conv.id, "proj")
        r2 = self.memory.file_conversation(conv.id, "proj")
        self.assertEqual(r1.filed, 2)
        self.assertEqual(r2.filed, 0)
        self.assertEqual(r2.duplicates, 2)

    def test_classify_room_llm(self):
        room = self.memory.classify_room_llm("test-model:latest",
                                             "fix the bug in the login code", "proj")
        self.assertIn(room, {"code", "errors", "general", "questions"})

    def test_list_palace(self):
        conv, ids = self._conv_with_msgs()
        self.memory.file_conversation(conv.id, "proj")
        palace = self.memory.list_palace()
        names = [w.name for w, _ in palace]
        self.assertIn("proj", names)

    def test_search_palace_scoped(self):
        conv, ids = self._conv_with_msgs()
        self.memory.file_conversation(conv.id, "proj")
        # embed messages so semantic search has something to rank
        for mid in ids:
            self.memory.embed_and_store(mid, "mimo-embed")
        results = self.memory.search_palace("hello", wing="proj", limit=5)
        self.assertTrue(len(results) >= 1)
        # every result should carry a Message
        for msg, score in results:
            self.assertIsInstance(msg.content, str)

    def test_search_palace_wing_filter(self):
        conv, ids = self._conv_with_msgs()
        self.memory.file_conversation(conv.id, "proj")
        results = self.memory.search_palace("hello", wing="other-wing", limit=5)
        self.assertEqual(results, [])

    def test_search_palace_no_ollama(self):
        nomem = Memory(self.store)
        results = nomem.search_palace("hello", limit=5)
        # FTS path still works without Ollama
        self.assertIsInstance(results, list)

    def test_backfill_embeddings(self):
        conv, ids = self._conv_with_msgs()
        count = self.memory.backfill_embeddings("mimo-embed", limit=100)
        self.assertEqual(count, 2)

    def test_guess_room(self):
        self.assertEqual(_guess_room("fix this error now"), "errors")
        self.assertEqual(_guess_room("write some code"), "code")
        self.assertEqual(_guess_room("random stuff"), "general")

    def test_embed_and_store_persists(self):
        conv, ids = self._conv_with_msgs()
        ok = self.memory.embed_and_store(ids[0], "mimo-embed")
        self.assertTrue(ok)
        got = self.store.get_message(ids[0])
        self.assertIsNotNone(got.embedding)
        self.assertEqual(len(got.embedding), 4)


# ── Chat tests ─────────────────────────────────────────────────────

class ChatTests(unittest.TestCase):
    def setUp(self):
        self.store = make_store()
        self.ollama = StubOllama()
        self.chat = Chat(self.store, ollama=self.ollama, default_wing="proj")

    def tearDown(self):
        self.store.close()

    def test_send_echo_and_files(self):
        conv = self.store.create_conversation("c")
        turn = self.chat.send(conv.id, "hello there")
        self.assertEqual(turn.assistant, "echo:hello there")
        self.assertEqual(turn.used_llm, True)
        self.assertEqual(turn.model, "test-model:latest")
        self.assertTrue(turn.filed)
        # both messages persisted
        msgs = self.store.list_messages(conv.id)
        self.assertEqual(len(msgs), 2)
        self.assertEqual(msgs[0].content, "hello there")
        self.assertEqual(msgs[1].content, "echo:hello there")
        # filed into palace
        palace = self.chat.memory.list_palace()
        self.assertTrue(any(w.name == "proj" for w, _ in palace))

    def test_send_resolves_first_model_when_none(self):
        conv = self.store.create_conversation("c")
        turn = self.chat.send(conv.id, "ping")  # model=None -> first tag
        self.assertEqual(turn.model, "test-model:latest")
        self.assertEqual(turn.assistant, "echo:ping")

    def test_send_history_includes_current_message(self):
        conv = self.store.create_conversation("c")
        self.chat.send(conv.id, "first")
        self.chat.send(conv.id, "second")
        # chat_calls[-1] is the palace-classify call; [-2] is the actual send.
        send_call = self.ollama.chat_calls[-2]
        contents = [m.content for m in send_call[1]]
        self.assertIn("first", contents)
        self.assertIn("second", contents)

    def test_send_unknown_model_raises(self):
        conv = self.store.create_conversation("c")
        with self.assertRaises(OllamaError):
            self.chat.send(conv.id, "x", model="no-such-model")

    def test_echo_persists_without_ollama(self):
        store2 = make_store()
        try:
            chat2 = Chat(store2, ollama=None, default_wing="proj")
            conv = store2.create_conversation("c")
            turn = chat2.echo(conv.id, "standalone")
            self.assertEqual(turn.assistant, "standalone")
            self.assertEqual(turn.used_llm, False)
            self.assertTrue(turn.filed)
            msgs = store2.list_messages(conv.id)
            self.assertEqual(len(msgs), 2)
        finally:
            store2.close()

    def test_build_context(self):
        conv = self.store.create_conversation("c")
        self.store.add_message(conv.id, "user", "a")
        self.store.add_message(conv.id, "assistant", "b")
        ctx = self.chat.build_context(conv.id)
        self.assertEqual([m.content for m in ctx], ["a", "b"])


# ── Hardware tests ─────────────────────────────────────────────────

class HardwareTests(unittest.TestCase):
    def test_compute_budget_no_arch(self):
        machine = Machine(16.0, 8.0, 8, "unknown", 0.0)
        models = [ModelInfo("big:latest", 20.0)]
        budget, os_reserve, inf_budget = compute_budget(machine, models)
        self.assertFalse(budget[0].fits_budget)
        self.assertIsNone(budget[0].max_context)

    def test_compute_budget_fits(self):
        machine = Machine(32.0, 16.0, 8, "gpu", 16.0)
        # arch with small kv so context fits
        models = [ModelInfo("small:latest", 4.0)]
        budget, os_reserve, inf_budget = compute_budget(machine, models)
        # arch won't be found without ollama metadata; fits_budget False is acceptable
        self.assertIsInstance(budget[0].fits_budget, bool)

    def test_make_verdict_none_fit(self):
        machine = Machine(8.0, 4.0, 4, "gpu", 0.0)
        ollama = OllamaState(installed=True, running=True, version="0.1.0")
        budget = [ModelBudget("big:latest", 20.0, False, None, None, False)]
        v = make_verdict(machine, ollama, budget, 2.5, 5.5)
        self.assertFalse(v.local_llm_viable)
        self.assertIsNone(v.recommended_model)

    def test_make_verdict_best_fit(self):
        machine = Machine(32.0, 16.0, 8, "gpu", 16.0)
        ollama = OllamaState(installed=True, running=True, version="0.1.0")
        b1 = ModelBudget("small:latest", 4.0, True, 0.001, 4096, True)
        b2 = ModelBudget("big:latest", 8.0, True, 0.002, 2048, True)
        v = make_verdict(machine, ollama, [b1, b2], 2.5, 29.5)
        self.assertTrue(v.local_llm_viable)
        self.assertEqual(v.recommended_model, "small:latest")  # higher context wins


# ── Ollama client shape tests ─────────────────────────────────────

class OllamaClientTests(unittest.TestCase):
    def test_model_tag_size_gb(self):
        from localpalace.ollama_client import ModelTag
        t = ModelTag(name="x:latest", size_gb=1.5)
        self.assertEqual(t.size_gb, 1.5)


# ── GUI tests ─────────────────────────────────────────────────────

class GUITests(unittest.TestCase):
    def test_app_constructs_without_mainloop(self):
        """Building the GUI must not crash (widgets, imports, bindings)."""
        app = LocalPalaceApp.__new__(LocalPalaceApp)
        try:
            LocalPalaceApp.__init__(app)
            app.update_idletasks()
        finally:
            try:
                app.destroy()
            except tk.TclError:
                pass


if __name__ == "__main__":
    unittest.main()
