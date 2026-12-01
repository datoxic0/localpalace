"""Ollama API client for LocalPalace.

Thin stdlib-only wrapper over Ollama's HTTP API at localhost:11434:
  - GET /api/tags        - list pulled models
  - GET /api/ps          - loaded models + context lengths
  - POST /api/chat       - chat completions (streaming + non-streaming)
  - POST /api/embed      - embeddings for semantic search
  - POST /api/pull       - pull a model (optional convenience)

All requests time out conservatively; network failures raise OllamaError.
Non-mutating except pull().
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Iterator, Optional

DEFAULT_BASE = "http://127.0.0.1:11434"

# Total deadline for a GENERATION (/api/chat), in seconds.
# The old hard-coded 180s killed thinking models on the iGPU: mimo-v2.6 still
# "Thinking" at step 3 > 180s -> socket timeout -> "Network error for
# /api/chat: timed out" -> task failed. Doubled to 360s (user directive
# 2026-12-01) and made overrideable without touching code:
#   set LOCALPALACE_OLLAMA_CHAT_TIMEOUT=900
# Cheap probes (tags/ps/embed) keep the short self.timeout below.
DEFAULT_CHAT_TIMEOUT = 360


class OllamaError(RuntimeError):
    """Raised for any Ollama transport or response failure."""

    def __init__(self, message: str, status: Optional[int] = None):
        super().__init__(message)
        self.status = status


@dataclass
class ChatMessage:
    role: str
    content: str
    tool_calls: Optional[list[dict[str, Any]]] = None
    tool_name: Optional[str] = None


@dataclass
class ChatResponse:
    model: str
    content: str
    done: bool
    raw: dict
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    thinking: str = ""


@dataclass
class ModelTag:
    name: str
    size_gb: float
    modified_at: Optional[str] = None


# Embedding-only models can't hold a conversation. /api/tags order is not
# guaranteed (nomic-embed-text sorted to index 0 once it was pulled), so any
# "pick the first model" logic would silently choose a model that can't chat.
_EMBED_ONLY_MARKERS = ("embed", "embedding", "bge", "minilm", "gte-", "e5-", "jina-")


def _inference_budget_gb() -> float:
    """RAM available for model weights, using hardware.compute_budget's policy.

    os_reserve = max(2.5 GB, 20% of total RAM); budget = total - reserve.
    Kept here as plain size math (no `ollama show` probes) because this runs on
    every default-model resolution and must stay cheap.
    """
    try:
        from .hardware import detect_machine
        machine = detect_machine()
    except Exception:
        return float("inf")
    reserve = max(2.5, machine.total_ram_gb * 0.20)
    return machine.total_ram_gb - reserve


def pick_chat_model(tags: list[ModelTag]) -> Optional[ModelTag]:
    """Best default chat model: chat-capable, and as capable as fits in RAM.

    Preference order:
      1. non-embedding models that fit the inference budget (largest first —
         max capability the machine can actually run)
      2. the smallest chat-capable model (nothing fits; minimize swapping)
      3. tags[0] as a last resort
    """
    if not tags:
        return None
    chat_tags = [t for t in tags if not any(m in t.name.lower() for m in _EMBED_ONLY_MARKERS)]
    if not chat_tags:
        return tags[0]

    budget = _inference_budget_gb()
    fitting = [t for t in chat_tags if t.size_gb and t.size_gb < budget]
    if fitting:
        return max(fitting, key=lambda t: t.size_gb)
    return min(chat_tags, key=lambda t: t.size_gb or float("inf"))


class OllamaClient:
    def __init__(self, base_url: str = DEFAULT_BASE, timeout: int = 180,
                 chat_timeout: Optional[int] = None):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        if chat_timeout is None:
            raw = os.environ.get("LOCALPALACE_OLLAMA_CHAT_TIMEOUT", "").strip()
            try:
                chat_timeout = int(raw) if raw else DEFAULT_CHAT_TIMEOUT
            except ValueError:
                chat_timeout = DEFAULT_CHAT_TIMEOUT
        self.chat_timeout = chat_timeout

    # ── low-level request ──────────────────────────────────────────

    def _request(self, method: str, path: str,
                 body: Optional[dict] = None,
                 stream: bool = False,
                 timeout: Optional[int] = None):
        url = f"{self.base_url}{path}"
        data = None
        headers = {"Content-Type": "application/json"}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            resp = urllib.request.urlopen(req, timeout=timeout or self.timeout)
        except urllib.error.HTTPError as e:
            raise OllamaError(f"HTTP {e.code} from {path}: {e.read().decode('utf-8', 'replace')[:200]}", e.code)
        except urllib.error.URLError as e:
            raise OllamaError(f"Cannot reach Ollama at {url}: {e}")
        except OSError as e:
            raise OllamaError(f"Network error for {path}: {e}")

        if stream:
            return resp
        try:
            raw = resp.read()
        finally:
            resp.close()
        return raw

    # ── endpoints ──────────────────────────────────────────────────

    def tags(self) -> list[ModelTag]:
        """List pulled models via GET /api/tags."""
        raw = self._request("GET", "/api/tags")
        data = json.loads(raw)
        tags: list[ModelTag] = []
        for m in data.get("models", []) or []:
            tags.append(ModelTag(
                name=m.get("name", ""),
                size_gb=round(m.get("size", 0) / (1024 * 1024 * 1024), 2),
                modified_at=m.get("modified_at"),
            ))
        return tags

    def ps(self) -> list[dict]:
        """List loaded models via GET /api/ps."""
        raw = self._request("GET", "/api/ps")
        data = json.loads(raw)
        return data.get("models", []) or []

    def chat(self, model: str, messages: list[ChatMessage],
             stream: bool = False,
             temperature: float = 0.1,
             num_ctx: Optional[int] = None,
             think: Optional[bool] = None,
             format_json: bool = False,
             tools: Optional[list[dict[str, Any]]] = None,
             timeout: Optional[int] = None) -> ChatResponse | Iterator[ChatResponse]:
        """POST /api/chat.

        When stream=False returns a single ChatResponse.
        When stream=True yields ChatResponse chunks.
        """
        options: dict = {"temperature": temperature}
        if num_ctx is not None:
            options["num_ctx"] = num_ctx

        formatted_msgs: list[dict[str, Any]] = []
        for m in messages:
            msg_dict: dict[str, Any] = {"role": m.role, "content": m.content}
            if m.tool_calls:
                msg_dict["tool_calls"] = m.tool_calls
            if m.tool_name:
                msg_dict["tool_name"] = m.tool_name
            formatted_msgs.append(msg_dict)

        body: dict = {
            "model": model,
            "messages": formatted_msgs,
            "stream": stream,
            "options": options,
        }
        if tools:
            body["tools"] = tools
        if format_json:
            body["format"] = "json"
        if think is not None:
            body["think"] = think

        # Always ask Ollama for a STREAM, even for blocking callers.
        # Why: with a plain non-streaming request the server sends ZERO bytes
        # until the whole answer exists, so the socket timeout becomes a total
        # deadline — and a thinking model (mimo-v2.6 on Intel Iris Xe) blows
        # through 180s at step 3 of the harness: "Network error for
        # /api/chat: timed out". Streaming makes the timeout mean "no token
        # for N seconds" (a real hang), which is the pause/resume behaviour
        # long thinking needs. The caller still gets one assembled response.
        effective = self.chat_timeout if timeout is None else timeout

        if stream:
            return self._stream_chat(body, timeout=effective)

        return self._chat_blocking(body, timeout=effective)

    def _chat_blocking(self, body: dict, timeout: Optional[int]) -> ChatResponse:
        """Consume an Ollama stream and return one assembled ChatResponse."""
        resp = self._request("POST", "/api/chat", body=body, stream=True, timeout=timeout)
        content_parts: list[str] = []
        thinking_parts: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        data: dict[str, Any] = {}
        try:
            for raw_line in resp:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    chunk = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if chunk.get("error"):
                    raise OllamaError(f"Ollama error from /api/chat: {chunk['error']}")
                message = chunk.get("message") or {}
                if message.get("content"):
                    content_parts.append(message["content"])
                if message.get("thinking"):
                    thinking_parts.append(message["thinking"])
                for tc in message.get("tool_calls") or []:
                    tool_calls.append(tc)
                data = chunk
                if chunk.get("done"):
                    break
        except OSError as exc:
            raise OllamaError(
                f"Network error for /api/chat: {exc} "
                f"(idle timeout {timeout}s between tokens — raise with "
                f"LOCALPALACE_OLLAMA_CHAT_TIMEOUT)"
            ) from None
        finally:
            resp.close()

        final_message = data.get("message") or {}
        return ChatResponse(
            model=data.get("model", body.get("model", "")),
            content="".join(content_parts) or (final_message.get("content") or ""),
            done=bool(data.get("done", True)),
            raw=data,
            tool_calls=tool_calls,
            thinking="".join(thinking_parts),
        )

    def _stream_chat(self, body: dict, timeout: Optional[int] = None) -> Iterator[ChatResponse]:
        resp = self._request("POST", "/api/chat", body=body, stream=True, timeout=timeout)
        try:
            for line in resp:
                line = line.strip()
                if not line:
                    continue
                try:
                    chunk = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if chunk.get("error"):
                    raise OllamaError(f"Ollama error from /api/chat: {chunk['error']}")
                message = chunk.get("message", {}) or {}
                yield ChatResponse(
                    model=chunk.get("model", body["model"]),
                    content=message.get("content", ""),
                    done=chunk.get("done", False),
                    raw=chunk,
                    # parity with the blocking path: streaming chunks carry
                    # thinking deltas and tool_calls too, and the UI reads both
                    tool_calls=message.get("tool_calls") or [],
                    thinking=message.get("thinking", "") or "",
                )
                if chunk.get("done"):
                    break
        except OSError as exc:
            raise OllamaError(
                f"Network error for /api/chat: {exc} "
                f"(idle timeout {timeout}s between tokens — raise with "
                f"LOCALPALACE_OLLAMA_CHAT_TIMEOUT)"
            ) from None
        finally:
            resp.close()

    def embed(self, model: str, input_text: str) -> list[float]:
        """POST /api/embed — returns embedding vector for input_text."""
        body = {"model": model, "input": input_text}
        raw = self._request("POST", "/api/embed", body=body)
        data = json.loads(raw)
        embeddings = data.get("embeddings") or data.get("embedding")
        if isinstance(embeddings, list) and embeddings and isinstance(embeddings[0], list):
            return [float(x) for x in embeddings[0]]
        if isinstance(embeddings, list):
            return [float(x) for x in embeddings]
        raise OllamaError(f"Unexpected /api/embed response shape: {data!r}")

    def pull(self, model: str, timeout: int = 0) -> None:
        """POST /api/pull — stream progress until complete. timeout=0 means no limit."""
        body = {"model": model, "stream": True}
        resp = self._request("POST", "/api/pull", body=body, stream=True, timeout=None)
        try:
            for line in resp:
                line = line.strip()
                if not line:
                    continue
                try:
                    chunk = json.loads(line)
                except json.JSONDecodeError:
                    continue
                status = chunk.get("status", "")
                if chunk.get("error"):
                    raise OllamaError(f"Pull failed: {chunk['error']}")
        finally:
            resp.close()
