"""LocalPalace web server — FastAPI backend for the modern web GUI.

REST + WebSocket endpoints:
  - Conversations & messages (CRUD)
  - Palace structure (wings → rooms → messages)
  - Search (FTS5 + semantic)
  - Chat with Ollama (streaming via WebSocket)
  - Agent harness (async, real tool execution, live WebSocket output)

Serves a dark, responsive single-page frontend under /static/.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Dict, Any

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .store import open_store, Store
from .memory import Memory, _guess_room as guess_room
from .chat import Chat
from .ollama_client import OllamaClient, OllamaError, pick_chat_model
from . import airllm_backend
from .agent import Agent
from .harness import Harness
from .hardware import detect_machine, diagnose
from .tools import list_tool_schemas, TOOLS

STATIC_DIR = Path(__file__).resolve().parent / "static"
logger = logging.getLogger("localpalace.analytics")


app = FastAPI(title="LocalPalace", version="0.2.0")

# ── token auth ────────────────────────────────────────────────────────
# Gap 6: LocalPalace answers on 127.0.0.1:8000, but every local process can
# talk to it. Setting LOCALPALACE_TOKEN turns the whole /api surface into a
# token-authenticated one. The token may arrive three ways:
#   Authorization: Bearer <token>        (the Msinga bridge sends this)
#   X-LocalPalace-Token: <token>
#   ?token=<token>  or the localpalace_token cookie  (so the browser UI keeps
#     working: opening /app?token=X validates once, sets an HttpOnly cookie,
#     and every later same-origin fetch carries it automatically)
# No token configured => unchanged open behaviour (the historical default).
AUTH_TOKEN = os.environ.get("LOCALPALACE_TOKEN", "").strip()
AUTH_COOKIE = "localpalace_token"
AUTH_HEADER = "x-localpalace-token"


def _tokens_match(supplied: Optional[str]) -> bool:
    """Constant-time compare; an unconfigured server accepts anything."""
    if not AUTH_TOKEN:
        return True
    if not supplied:
        return False
    return hmac.compare_digest(supplied.encode("utf-8"), AUTH_TOKEN.encode("utf-8"))


def _supplied_token(request: Request) -> Optional[str]:
    auth = request.headers.get("authorization") or ""
    if auth[:7].lower() == "bearer ":
        return auth[7:].strip()
    return (
        request.headers.get(AUTH_HEADER)
        or request.query_params.get("token")
        or request.cookies.get(AUTH_COOKIE)
    )


@app.middleware("http")
async def _token_auth(request: Request, call_next):
    path = request.url.path
    query_token = request.query_params.get("token")

    # A valid ?token= on ANY URL (notably /app) is remembered in a cookie, so
    # the browser UI keeps working without being rewritten to send headers.
    if (
        AUTH_TOKEN
        and query_token
        and _tokens_match(query_token)
        and not request.cookies.get(AUTH_COOKIE)
    ):
        response = await call_next(request)
        response.set_cookie(
            AUTH_COOKIE, AUTH_TOKEN, httponly=True, samesite="strict", path="/"
        )
        return response

    # Browser bootstrap: the SPA is served on the bare page load with no
    # credentials (it cannot know the token), so hand it the cookie THERE.
    # SameSite=Strict keeps this cookie off every cross-origin request, and
    # /api/* still demands a real credential — the bridge uses Bearer.
    if AUTH_TOKEN and not path.startswith("/api/"):
        response = await call_next(request)
        if not request.cookies.get(AUTH_COOKIE):
            response.set_cookie(
                AUTH_COOKIE, AUTH_TOKEN, httponly=True, samesite="strict", path="/"
            )
        return response

    if AUTH_TOKEN and path.startswith("/api/"):
        if not _tokens_match(_supplied_token(request)):
            return JSONResponse({"detail": "unauthorized"}, status_code=401)

    return await call_next(request)


def _ws_authorized(websocket: WebSocket) -> bool:
    """WebSockets bypass HTTP middleware, so they check here."""
    if not AUTH_TOKEN:
        return True
    supplied = (
        websocket.query_params.get("token")
        or websocket.headers.get(AUTH_HEADER)
        or websocket.cookies.get(AUTH_COOKIE)
    )
    auth = websocket.headers.get("authorization") or ""
    if auth[:7].lower() == "bearer ":
        supplied = auth[7:].strip()
    return _tokens_match(supplied)

# ── shared state (opened lazily) ──────────────────────────────────────

_store: Optional[Store] = None
_memory: Optional[Memory] = None
_ollama: Optional[OllamaClient] = None
_chat: Optional[Chat] = None
_analytics = None


def _get_store() -> Store:
    global _store
    if _store is None:
        _store = open_store()
    return _store


def _get_memory() -> Memory:
    global _memory
    if _memory is None:
        _memory = Memory(_get_store(), _get_ollama())
    return _memory


def _get_ollama() -> OllamaClient:
    global _ollama
    if _ollama is None:
        _ollama = OllamaClient()
    return _ollama


def _get_chat() -> Chat:
    global _chat
    if _chat is None:
        _chat = Chat(_get_store(), _get_ollama(), default_wing="default")
    return _chat


def _get_analytics():
    global _analytics
    if _analytics is None:
        from .analytics import AnalyticsStore
        _analytics = AnalyticsStore()
    return _analytics


def _record_analytics_run(run: dict[str, Any]) -> None:
    """Best-effort instrumentation must never turn a completed task into a failure."""
    try:
        _get_analytics().record_runs([run])
    except Exception:
        logger.exception("Could not write run metrics to the DuckDB ledger")


# ── task store for async harness ──────────────────────────────────────

class TaskStore:
    """In-memory store for running harness tasks with output queues."""

    def __init__(self):
        self._tasks: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()

    def create(self, task_id: str) -> None:
        with self._lock:
            self._tasks[task_id] = {
                "status": "running",
                "result": None,
                "output": [],       # list of output lines
                "done": False,
                "error": None,
            }

    def append(self, task_id: str, line: str, kind: str = "info") -> None:
        with self._lock:
            t = self._tasks.get(task_id)
            if t:
                t["output"].append({"kind": kind, "line": line, "ts": time.time()})

    def complete(self, task_id: str, result: Optional[str]) -> None:
        with self._lock:
            t = self._tasks.get(task_id)
            if t:
                t["status"] = "completed"
                t["result"] = result
                t["done"] = True

    def fail(self, task_id: str, error: str) -> None:
        with self._lock:
            t = self._tasks.get(task_id)
            if t:
                t["status"] = "failed"
                t["error"] = error
                t["done"] = True

    def get(self, task_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            return self._tasks.get(task_id)

    def output_snapshot(self, task_id: str) -> list:
        with self._lock:
            t = self._tasks.get(task_id)
            if t:
                return list(t["output"])
            return []


task_store = TaskStore()


# ── request/response models ───────────────────────────────────────────

class ConversationIn(BaseModel):
    title: str = ""


class MessageIn(BaseModel):
    conversation_id: int
    content: str
    model: Optional[str] = None
    wing: Optional[str] = None
    stream: bool = False


class SearchIn(BaseModel):
    query: str
    wing: Optional[str] = None
    room: Optional[str] = None
    limit: int = 10
    semantic: bool = True


class HarnessRunIn(BaseModel):
    objective: str
    model: Optional[str] = None
    num_ctx: Optional[int] = None


class AnalyticsRunIn(BaseModel):
    run_id: str = Field(min_length=1, max_length=80)
    source: str = Field(pattern="^(loam|localpalace)$")
    backend: str = Field(pattern="^(ollama|localpalace|airllm|openrouter|nvidia|tokenrouter|groq|gemini|unknown)$")
    model: str = Field(default="unknown", max_length=256)
    quantization: Optional[str] = Field(default=None, max_length=64)
    task_type: str = Field(pattern="^(chat|agent_chat|harness)$")
    route_db: str = Field(default="sqlite", max_length=32)
    started_at: datetime
    completed_at: datetime
    retrieval_ms: Optional[int] = Field(default=None, ge=0)
    prompt_build_ms: Optional[int] = Field(default=None, ge=0)
    ttft_ms: Optional[int] = Field(default=None, ge=0)
    inference_ms: Optional[int] = Field(default=None, ge=0)
    tool_exec_ms: Optional[int] = Field(default=None, ge=0)
    total_ms: int = Field(ge=0)
    prompt_tokens: Optional[int] = Field(default=None, ge=0)
    completion_tokens: Optional[int] = Field(default=None, ge=0)
    tool_call_count: int = Field(default=0, ge=0, le=10000)
    tool_calls_valid: Optional[bool] = None
    exit_status: str = Field(pattern="^(ok|failed|cancelled)$")
    error_class: Optional[str] = Field(default=None, max_length=128)


class AnalyticsBatchIn(BaseModel):
    runs: list[AnalyticsRunIn] = Field(min_length=1, max_length=100)


class WingIn(BaseModel):
    name: str


class RoomIn(BaseModel):
    wing: str
    name: str


class MineIn(BaseModel):
    wing: str = "default"
    use_llm: bool = False
    model: Optional[str] = None


# ── conversations ─────────────────────────────────────────────────────

@app.get("/api/conversations")
def list_conversations(limit: int = 50):
    store = _get_store()
    convs = store.list_conversations(limit=limit)
    out = []
    for c in convs:
        msgs = store.list_messages(c.id, limit=500)
        out.append(
            {
                "id": c.id,
                "title": c.title,
                "created_at": c.created_at,
                "updated_at": c.updated_at,
                "message_count": len(msgs),
            }
        )
    return out


@app.post("/api/conversations")
def create_conversation(body: ConversationIn):
    store = _get_store()
    convo = store.create_conversation(body.title)
    return {
        "id": convo.id,
        "title": convo.title,
        "created_at": convo.created_at,
        "updated_at": convo.updated_at,
        "message_count": 0,
    }


@app.patch("/api/conversations/{conversation_id}")
def update_conversation(conversation_id: int, body: ConversationIn):
    store = _get_store()
    if not store.update_conversation(conversation_id, title=body.title):
        raise HTTPException(status_code=404, detail="Conversation not found")
    convo = store.get_conversation(conversation_id)
    return {
        "id": convo.id,
        "title": convo.title,
        "created_at": convo.created_at,
        "updated_at": convo.updated_at,
    }


@app.delete("/api/conversations/{conversation_id}")
def delete_conversation(conversation_id: int):
    store = _get_store()
    if not store.delete_conversation(conversation_id):
        raise HTTPException(status_code=404, detail="Conversation not found")
    return {"deleted": True, "id": conversation_id}


@app.post("/api/conversations/{conversation_id}/mine")
def mine_conversation(conversation_id: int, body: MineIn):
    store = _get_store()
    if store.get_conversation(conversation_id) is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    memory = _get_memory()
    res = memory.file_conversation(
        conversation_id,
        body.wing or "default",
        use_llm=body.use_llm,
        model=body.model,
    )
    return {
        "filed": res.filed,
        "skipped": res.skipped,
        "duplicates": res.duplicates,
        "wings": res.wings,
        "rooms": res.rooms,
    }


@app.get("/api/conversations/{conversation_id}/messages")
def get_messages(conversation_id: int, limit: int = 500, offset: int = 0):
    store = _get_store()
    msgs = store.list_messages(conversation_id, limit=limit, offset=offset)
    return [
        {
            "id": m.id,
            "conversation_id": m.conversation_id,
            "role": m.role,
            "content": m.content,
            "created_at": m.created_at,
            "model": m.model,
        }
        for m in msgs
    ]


@app.post("/api/conversations/{conversation_id}/messages")
def add_message(conversation_id: int, body: MessageIn):
    store = _get_store()
    chat = _get_chat()
    if not body.stream or body.model is None:
        turn = chat.send(
            conversation_id=conversation_id,
            user_text=body.content,
            model=body.model,
            wing=body.wing,
        )
        return {
            "assistant": {
                "content": turn.assistant,
                "model": turn.model,
                "used_llm": turn.used_llm,
                "filed": turn.filed,
                "room": turn.room,
            },
        }
    user_msg = store.add_message(
        conversation_id=conversation_id,
        role="user",
        content=body.content,
        model=body.model,
    )
    return {"user_message_id": user_msg.id, "stream": True}


# ── palace ────────────────────────────────────────────────────────────

@app.get("/api/palace")
def get_palace():
    memory = _get_memory()
    palace = memory.list_palace()
    out = []
    for wing, rooms in palace:
        room_list = []
        for room in rooms:
            store = _get_store()
            msgs = store.list_drawer_messages(room.id, limit=50)
            room_list.append(
                {
                    "id": room.id,
                    "name": room.name,
                    "wing_id": room.wing_id,
                    "message_count": len(msgs),
                    "messages": [
                        {
                            "id": m.id,
                            "role": m.role,
                            "content": m.content[:200],
                            "created_at": m.created_at,
                        }
                        for m in msgs
                    ],
                }
            )
        out.append({"id": wing.id, "name": wing.name, "rooms": room_list})
    return out


@app.post("/api/palace/wings")
def create_wing(body: WingIn):
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Wing name is required")
    store = _get_store()
    wing = store.get_or_create_wing(name)
    return {"id": wing.id, "name": wing.name, "created_at": wing.created_at}


@app.post("/api/palace/rooms")
def create_room(body: RoomIn):
    wing_name = body.wing.strip()
    room_name = body.name.strip()
    if not wing_name or not room_name:
        raise HTTPException(status_code=400, detail="Wing and room names are required")
    store = _get_store()
    room = store.get_or_create_room(wing_name, room_name)
    return {"id": room.id, "wing_id": room.wing_id, "name": room.name, "created_at": room.created_at}


@app.get("/api/settings")
def get_settings():
    store = _get_store()
    return {"db_path": str(store.db_path)}


# ── external memory ingest (Msinga bridge) ────────────────────────────

class MemoryIn(BaseModel):
    """A memory handed over by the Msinga Campus Server hive."""
    content: str
    wing: str = "msinga-hive"
    room: Optional[str] = None          # defaults to the room heuristic
    role: str = "user"                  # user | assistant | system
    conversation: str = "Msinga Hive Sync"
    source: str = "msinga-campus-server"
    file: bool = True                   # also place it in a wing/room drawer


@app.post("/api/memory/ingest")
def ingest_memory(body: MemoryIn):
    """Write an external memory into LocalPalace WITHOUT calling an LLM.

    `Chat.send` always resolves a model and calls Ollama, so a bridge that
    pushed memories through the chat endpoint would silently burn a generation
    per memory. This path writes straight to the store and files the drawer.
    """
    content = (body.content or "").strip()
    if not content:
        raise HTTPException(status_code=400, detail="content is required")
    if body.role not in ("user", "assistant", "system"):
        raise HTTPException(status_code=400, detail="role must be user/assistant/system")

    store = _get_store()

    # One durable sync conversation, reused across pushes.
    convo = None
    for c in store.list_conversations(limit=500):
        if c.title == body.conversation:
            convo = c
            break
    if convo is None:
        convo = store.create_conversation(body.conversation)

    msg = store.add_message(
        conversation_id=convo.id,
        role=body.role,
        content=content,
        embedding=None,
        model=body.source,
    )

    wing = (body.wing or "msinga-hive").strip() or "msinga-hive"
    room = (body.room or "").strip() or guess_room(content)
    filed = False
    if body.file:
        try:
            _get_memory().file_message(msg, wing, room)
            filed = True
        except Exception:
            filed = False

    return {
        "id": msg.id,
        "conversation_id": convo.id,
        "filed": filed,
        "wing": wing,
        "room": room,
        "source": body.source,
    }


@app.get("/api/hardware")
def get_hardware():
    return diagnose(detect_machine())


# ── search ────────────────────────────────────────────────────────────

@app.post("/api/search")
def search(body: SearchIn):
    memory = _get_memory()
    results = memory.search_palace(
        body.query, wing=body.wing, room=body.room,
        limit=body.limit, semantic=body.semantic,
    )
    store = _get_store()
    out = []
    for msg, score in results:
        locs = store.message_locations(msg.id)
        out.append(
            {
                "id": msg.id,
                "role": msg.role,
                "content": msg.content,
                "conversation_id": msg.conversation_id,
                "score": score,
                "locations": locs,
            }
        )
    return out


# ── ollama ────────────────────────────────────────────────────────────

@app.get("/api/ollama/status")
def ollama_status():
    """Health probe for Ollama — always returns 200 so the UI can render offline state."""
    ollama = _get_ollama()
    try:
        tags = ollama.tags()
        loaded = []
        try:
            loaded = ollama.ps()
        except OllamaError:
            pass
        return {
            "online": True,
            "models": [
                {"name": t.name, "size_gb": t.size_gb, "modified_at": t.modified_at}
                for t in tags
            ],
            "loaded": loaded,
            "error": None,
        }
    except OllamaError as exc:
        return {"online": False, "models": [], "loaded": [], "error": str(exc)}


@app.get("/api/ollama/tags")
def ollama_tags():
    """List pulled models — returns 200 with online/offline envelope so UI stays responsive."""
    ollama = _get_ollama()
    try:
        tags = ollama.tags()
        models = [
            {"name": t.name, "size_gb": t.size_gb, "modified_at": t.modified_at}
            for t in tags
        ]
        if airllm_backend.configured_model():
            models.append({"name": airllm_backend.display_name(), "size_gb": 0.0, "modified_at": None})
        return {
            "online": True,
            "models": models,
            "error": None,
        }
    except OllamaError as exc:
        # Never 502 — the UI handles offline state gracefully
        models = []
        if airllm_backend.configured_model():
            models.append({"name": airllm_backend.display_name(), "size_gb": 0.0, "modified_at": None})
        return {"online": False, "models": models, "error": str(exc)}


@app.post("/api/ollama/start")
def ollama_start():
    """Start the Ollama daemon if it is down and WAIT for real readiness.

    LocalPalace owns the Ollama lifecycle (hardware.ensure_ollama_server):
    callers such as the Msinga AI toggle ask US to launch it instead of
    spawning the binary themselves, so drive resolution, the portable
    OLLAMA_MODELS wiring and the readiness loop live in exactly one place.
    Authenticated like every /api/* route by the token middleware.
    """
    from .hardware import ensure_ollama_server

    # 90 s = measured cold-start headroom (~52 s on this machine) plus margin
    # when this call queues behind the boot thread's ensure on the lock.
    result = ensure_ollama_server(timeout_s=90.0)
    # Same envelope style as /api/ollama/status: 200 + online flag.
    return {"ok": bool(result.get("online")), **result}


# ── harness (async) ───────────────────────────────────────────────────

@app.post("/api/analytics/runs")
def analytics_ingest(body: AnalyticsBatchIn):
    """Accept an idempotent batch of privacy-minimized run summaries from Loam."""
    runs = [item.model_dump() for item in body.runs]
    try:
        run_ids = _get_analytics().record_runs(runs)
    except ImportError as exc:
        raise HTTPException(status_code=503, detail="DuckDB analytics dependency is unavailable.") from exc
    except Exception as exc:
        logger.exception("Analytics batch could not be committed")
        raise HTTPException(status_code=500, detail="Analytics batch could not be committed.") from exc
    return {"accepted": len(run_ids), "run_ids": run_ids}


@app.get("/api/analytics/summary")
def analytics_summary(days: int = 30, source: Optional[str] = None):
    if days < 1 or days > 90:
        raise HTTPException(status_code=400, detail="days must be between 1 and 90.")
    if source not in (None, "loam", "localpalace"):
        raise HTTPException(status_code=400, detail="source must be loam or localpalace.")
    try:
        return {"days": days, "groups": _get_analytics().summary(days=days, source=source)}
    except ImportError as exc:
        raise HTTPException(status_code=503, detail="DuckDB analytics dependency is unavailable.") from exc


@app.get("/api/analytics/runs")
def analytics_recent_runs(limit: int = 100):
    if limit < 1 or limit > 500:
        raise HTTPException(status_code=400, detail="limit must be between 1 and 500.")
    try:
        return {"runs": _get_analytics().recent_runs(limit=limit)}
    except ImportError as exc:
        raise HTTPException(status_code=503, detail="DuckDB analytics dependency is unavailable.") from exc

@app.get("/api/harness/tools")
def harness_tools():
    schemas = list_tool_schemas()
    return [
        {
            "name": s["function"]["name"],
            "description": s["function"]["description"],
            "parameters": s["function"]["parameters"],
        }
        for s in schemas
    ]


@app.post("/api/harness/run")
def harness_run(body: HarnessRunIn):
    """Start the agent asynchronously and return a task ID immediately."""
    store = _get_store()
    ollama = _get_ollama()
    model = body.model
    if model is None:
        tags = ollama.tags()
        if not tags:
            raise HTTPException(
                status_code=400,
                detail="No Ollama models found. Pull a model first.",
            )
        model = tags[0].name
        picked = pick_chat_model(tags)
        if picked is not None:
            model = picked.name

    from .governance import tune_for_model
    tuned = tune_for_model(model=model, requested_ctx=body.num_ctx if body.num_ctx and body.num_ctx > 0 else None)
    effective_ctx = tuned.num_ctx

    task_id = str(uuid.uuid4())
    task_store.create(task_id)
    task_store.append(task_id, f"[harness] Task: {body.objective}", "info")
    task_store.append(
        task_id, f"[harness] Model: {model}  num_ctx: {effective_ctx} (auto-tuned)", "info"
    )
    task_store.append(
        task_id,
        f"[harness] Tools: {', '.join(sorted(TOOLS))}",
        "info",
    )
    task_store.append(task_id, "-" * 50, "info")

    def _run_agent() -> None:
        started_at = datetime.now(timezone.utc)
        started_clock = time.monotonic()
        run_status = "ok"
        error_class = None
        tool_call_count = 0
        tool_exec_ms = 0
        try:
            h = Harness(store, ollama, model=model, num_ctx=effective_ctx)

            def _emit(kind: str, line: str) -> None:
                nonlocal tool_call_count, tool_exec_ms
                if line.startswith("[tool] "):
                    tool_call_count += 1
                duration = re.search(r"\[result .*?·\s*(\d+)ms\]", line)
                if duration:
                    tool_exec_ms += int(duration.group(1))
                task_store.append(task_id, line, kind)

            try:
                task_result = h.run(body.objective, on_event=_emit)
                final_text = task_result.result
            except Exception as exc:
                run_status = "failed"
                error_class = type(exc).__name__
                task_store.append(task_id, f"[harness] ERROR: {exc}", "err")
                task_store.fail(task_id, str(exc))
                return

            if final_text:
                task_store.append(task_id, "FINAL ANSWER:", "info")
                task_store.append(task_id, final_text, "ok")
            task_store.append(task_id, "=" * 50, "info")
            task_store.complete(task_id, final_text)
        except Exception as exc:  # noqa: BLE001
            run_status = "failed"
            error_class = type(exc).__name__
            task_store.append(task_id, f"[harness] ERROR: {exc}", "err")
            task_store.fail(task_id, str(exc))
        finally:
            completed_at = datetime.now(timezone.utc)
            _record_analytics_run({
                "run_id": task_id, "source": "localpalace", "backend": "ollama",
                "model": model, "task_type": "harness", "route_db": "sqlite",
                "started_at": started_at, "completed_at": completed_at,
                "total_ms": max(0, int((time.monotonic() - started_clock) * 1000)),
                "tool_call_count": tool_call_count, "tool_exec_ms": tool_exec_ms,
                "exit_status": run_status,
                "error_class": error_class,
            })

    thread = threading.Thread(target=_run_agent, daemon=True)
    thread.start()

    return {
        "task_id": task_id,
        "status": "running",
        "objective": body.objective,
    }


@app.get("/api/harness/task/{task_id}")
def harness_task_status(task_id: str):
    t = task_store.get(task_id)
    if not t:
        raise HTTPException(status_code=404, detail="Task not found")
    return {
        "task_id": task_id,
        "status": t["status"],
        "result": t["result"],
        "error": t["error"],
        "done": t["done"],
        "output": t["output"],
    }


# ── websocket streaming chat ──────────────────────────────────────────

@app.websocket("/api/stream/{conversation_id}")
async def stream_chat(websocket: WebSocket, conversation_id: int):
    if not _ws_authorized(websocket):
        await websocket.close(code=4401)
        return
    await websocket.accept()
    store = _get_store()
    chat = _get_chat()
    ollama = _get_ollama()
    model: Optional[str] = None
    wing = "default"

    try:
        while True:
            data = await websocket.receive_text()
            try:
                payload = json.loads(data)
            except json.JSONDecodeError:
                await websocket.send_text(
                    json.dumps({"type": "error", "error": "Invalid JSON"})
                )
                continue

            msg_type = payload.get("type", "chat")

            if msg_type == "chat":
                content = payload.get("content", "")
                model = payload.get("model", model)
                wing = payload.get("wing", wing)
                mode = payload.get("mode", "chat")

                if not model:
                    try:
                        tags = ollama.tags()
                        if not tags:
                            await websocket.send_text(
                                json.dumps(
                                    {"type": "error", "error": "No Ollama models found."}
                                )
                            )
                            continue
                        picked = pick_chat_model(tags)
                        model = picked.name if picked else tags[0].name
                    except OllamaError as exc:
                        await websocket.send_text(
                            json.dumps({"type": "error", "error": str(exc)})
                        )
                        continue

                if mode == "agent":
                    if model.startswith("airllm:"):
                        await websocket.send_text(json.dumps({
                            "type": "error",
                            "error": "AirLLM supports plain chat only. Select an Ollama model for Agent Mode and tool use.",
                        }))
                        continue
                    # Run full ReAct agent with real OS tools inside this chat!
                    user_msg = store.add_message(
                        conversation_id=conversation_id,
                        role="user",
                        content=content,
                        model=model,
                    )
                    await websocket.send_text(
                        json.dumps(
                            {
                                "type": "user_message",
                                "id": user_msg.id,
                                "content": content,
                                "role": "user",
                            }
                        )
                    )
                    loop = asyncio.get_running_loop()
                    event_queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()

                    def _on_agent_event(kind: str, line: str) -> None:
                        loop.call_soon_threadsafe(event_queue.put_nowait, (kind, line))

                    def _run_chat_agent() -> str:
                        ag = Agent(
                            store=store,
                            ollama=ollama,
                            model=model,
                            memory=chat.memory,
                            on_event=_on_agent_event,
                        )
                        return ag.run(content, conversation_id=conversation_id)

                    fut = loop.run_in_executor(None, _run_chat_agent)
                    streamed_log: list[str] = []
                    while not fut.done() or not event_queue.empty():
                        try:
                            kind, line = await asyncio.wait_for(event_queue.get(), timeout=0.15)
                            chunk_str = f"{line}\n"
                            streamed_log.append(line)
                            await websocket.send_text(
                                json.dumps(
                                    {
                                        "type": "token",
                                        "content": chunk_str,
                                        "model": model,
                                    }
                                )
                            )
                        except asyncio.TimeoutError:
                            continue

                    try:
                        final_answer = fut.result()
                    except Exception as exc:  # noqa: BLE001
                        await websocket.send_text(
                            json.dumps({"type": "error", "error": str(exc)})
                        )
                        continue

                    if final_answer:
                        await websocket.send_text(
                            json.dumps(
                                {
                                    "type": "token",
                                    "content": f"\n{final_answer}",
                                    "model": model,
                                }
                            )
                        )

                    assistant_msg = store.add_message(
                        conversation_id=conversation_id,
                        role="assistant",
                        content=final_answer,
                        model=model,
                    )
                    await websocket.send_text(
                        json.dumps(
                            {
                                "type": "done",
                                "id": assistant_msg.id,
                                "content": final_answer,
                                "model": model,
                                "used_llm": True,
                                "filed": False,
                                "room": None,
                            }
                        )
                    )
                    continue

                user_msg = store.add_message(
                    conversation_id=conversation_id,
                    role="user",
                    content=content,
                    model=model,
                )
                await websocket.send_text(
                    json.dumps(
                        {
                            "type": "user_message",
                            "id": user_msg.id,
                            "content": content,
                            "role": "user",
                        }
                    )
                )

                history = store.list_messages(conversation_id, limit=200)
                from .ollama_client import ChatMessage
                from .governance import STRICT_TRUTH_PROMPT, tune_for_model
                import os as _os

                tuned = tune_for_model(model=model)
                sys_intro = ChatMessage(
                    "system",
                    f"You are running inside LocalPalace, a local AI agent harness & memory palace "
                    f"powered by Ollama (cwd: {_os.getcwd()}). "
                    f"In plain Chat mode you respond conversationally; when the user enables Agent Mode "
                    f"or uses the Harness tab, you have real OS tools (execute_command, read_file, "
                    f"write_file, edit_file, list_directory, find_files, search_files).\n\n"
                    f"{STRICT_TRUTH_PROMPT}\n{tuned.to_prompt_block()}",
                )
                msgs = [sys_intro] + [ChatMessage(m.role, m.content) for m in history]

                is_airllm = model.startswith("airllm:")
                try:
                    if is_airllm:
                        if not airllm_backend.is_available() or model != airllm_backend.display_name():
                            raise RuntimeError(
                                "AirLLM model is unavailable. Install the optional dependency and set "
                                "LOCALPALACE_AIRLLM_MODEL, then restart LocalPalace."
                            )
                        response_queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()
                        loop = asyncio.get_running_loop()

                        def _produce_airllm() -> None:
                            try:
                                for text_chunk in airllm_backend.stream_chat(
                                    [(m.role, m.content) for m in msgs], max_new_tokens=512
                                ):
                                    loop.call_soon_threadsafe(response_queue.put_nowait, ("chunk", text_chunk))
                            except Exception as error:
                                loop.call_soon_threadsafe(response_queue.put_nowait, ("error", error))
                            finally:
                                loop.call_soon_threadsafe(response_queue.put_nowait, ("done", None))

                        loop.run_in_executor(None, _produce_airllm)

                        async def _airllm_responses():
                            while True:
                                kind, value = await response_queue.get()
                                if kind == "done":
                                    return
                                if kind == "error":
                                    raise RuntimeError(f"AirLLM generation failed: {value}") from value
                                yield value

                        responses = _airllm_responses()
                    else:
                        resp = ollama.chat(
                            model=model,
                            messages=msgs,
                            stream=True,
                            temperature=0.0,
                            num_ctx=tuned.num_ctx,
                        )
                        responses = (chunk.content for chunk in resp)
                except (OllamaError, RuntimeError) as exc:
                    await websocket.send_text(json.dumps({"type": "error", "error": str(exc)}))
                    continue

                assistant_text = ""
                assistant_model = model
                try:
                    if is_airllm:
                        async for chunk_text in responses:
                            if chunk_text:
                                assistant_text += chunk_text
                                await websocket.send_text(json.dumps({
                                    "type": "token", "content": chunk_text, "model": model,
                                }))
                                await asyncio.sleep(0)
                    else:
                        for chunk_text in responses:
                            if chunk_text:
                                assistant_text += chunk_text
                                await websocket.send_text(json.dumps({
                                    "type": "token", "content": chunk_text, "model": model,
                                }))
                                await asyncio.sleep(0)
                except Exception as exc:
                    await websocket.send_text(
                        json.dumps({"type": "error", "error": str(exc)})
                    )
                    continue

                if not assistant_text:
                    await websocket.send_text(
                        json.dumps(
                            {
                                "type": "error",
                                "error": "Empty response from Ollama.",
                            }
                        )
                    )
                    continue

                assistant_msg = store.add_message(
                    conversation_id=conversation_id,
                    role="assistant",
                    content=assistant_text,
                    model=assistant_model,
                )
                try:
                    user_room = chat.memory.classify_room_llm(
                        assistant_model, content, wing
                    )
                    chat.memory.file_message(user_msg, wing, user_room)
                    chat.memory.file_message(assistant_msg, wing, user_room)
                    filed = True
                    room = user_room
                except OllamaError:
                    filed = False
                    room = None

                await websocket.send_text(
                    json.dumps(
                        {
                            "type": "done",
                            "id": assistant_msg.id,
                            "content": assistant_text,
                            "model": assistant_model,
                            "used_llm": True,
                            "filed": filed,
                            "room": room,
                        }
                    )
                )

            elif msg_type == "ping":
                await websocket.send_text(json.dumps({"type": "pong"}))
            else:
                await websocket.send_text(
                    json.dumps({"type": "error", "error": f"Unknown type: {msg_type}"})
                )

    except WebSocketDisconnect:
        return


# ── websocket for harness output ──────────────────────────────────────

@app.websocket("/api/harness/stream/{task_id}")
async def harness_stream(websocket: WebSocket, task_id: str):
    if not _ws_authorized(websocket):
        await websocket.close(code=4401)
        return
    await websocket.accept()
    t = task_store.get(task_id)
    if not t:
        await websocket.send_text(
            json.dumps({"type": "error", "error": "Task not found"})
        )
        await websocket.close()
        return

    # Send existing output first, then stream until done. A client that
    # navigates away / closes the tab mid-run raises WebSocketDisconnect(1006)
    # from send_text — that must end THIS socket quietly, not bubble an
    # unhandled traceback through the ASGI stack (measured 2026-12-01).
    try:
        for entry in task_store.output_snapshot(task_id):
            await websocket.send_text(
                json.dumps({"type": "line", "kind": entry["kind"], "line": entry["line"]})
            )

        last_index = len(t["output"])
        while not t["done"]:
            await asyncio.sleep(0.5)
            current = task_store.get(task_id)
            if not current:
                break
            new_output = current["output"][last_index:]
            for entry in new_output:
                await websocket.send_text(
                    json.dumps(
                        {
                            "type": "line",
                            "kind": entry["kind"],
                            "line": entry["line"],
                        }
                    )
                )
            last_index = len(current["output"])

        # Send final status
        final = task_store.get(task_id)
        if final:
            await websocket.send_text(
                json.dumps(
                    {
                        "type": "done",
                        "status": final["status"],
                        "result": final["result"],
                        "error": final["error"],
                    }
                )
            )
    except (WebSocketDisconnect, RuntimeError):
        # 1006: peer gone. RuntimeError: send on an already-closed socket.
        return


# ── static frontend ───────────────────────────────────────────────────

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
def index():
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.get("/health")
def health():
    """Liveness probe for local monitors (the OpenCode service polls this).

    Returns status only — no palace data — so it stays unauthenticated by
    design, exactly like the SPA routes.
    """
    return {"status": "ok", "service": "localpalace"}


@app.get("/app")
def app_alias():
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.on_event("startup")
def _ensure_ollama_on_boot():
    """LocalPalace owns the Ollama lifecycle: bring the daemon up with us.

    Any launch path that reaches `python -m localpalace web` (the bat, the
    Msinga AI toggle, a bare CLI) therefore gets a serving Ollama without
    the caller knowing how to spawn it — drive resolution, the portable
    OLLAMA_MODELS wiring and the readiness wait all live in
    hardware.ensure_ollama_server, nowhere else.

    Runs in a background thread so the web server binds :8000 immediately;
    callers that must BLOCK on readiness use POST /api/ollama/start.
    """
    def _run():
        try:
            from .hardware import ensure_ollama_server
            ensure_ollama_server(timeout_s=30.0)
        except Exception:
            pass  # inference availability must never take the web server down

    threading.Thread(target=_run, daemon=True, name="ollama-ensure").start()


@app.on_event("shutdown")
def _shutdown():
    global _store, _analytics
    if _store is not None:
        try:
            _store.close()
        except Exception:
            pass
        _store = None
    if _analytics is not None:
        try:
            _analytics.close()
        except Exception:
            pass
        _analytics = None
