"""Context compaction for small-model Ollama limits.

Ollama's default num_ctx is 4096 tokens. Small models (Gemma3, CodeLLama,
etc.) run out of context mid-task and the conversation dies. This module
compacts older conversation history into a running summary when usage
approaches the limit, so tasks never stop for lack of context.

Strategy:
  - Track token usage (approximated by char count / 4).
  - When usage > COMPACT_THRESHOLD (default 80% of limit), summarize all
    messages older than KEEP_RECENT into one compact summary message.
  - The summary preserves: decisions made, facts learned, tool results, and
    the current objective. It replaces the old messages in the context window.
  - Never compacts the last KEEP_RECENT messages (the live working context).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .ollama_client import OllamaClient, OllamaError, ChatMessage


DEFAULT_NUM_CTX = 4096
COMPACT_THRESHOLD = 0.80  # compact when usage exceeds 80%
KEEP_RECENT = 6  # always keep the most recent N messages verbatim


@dataclass
class CompactionResult:
    compacted: bool
    summary: Optional[str]
    tokens_saved: int
    remaining_messages: int


def approx_tokens(text: str) -> int:
    """Rough token estimate: 4 chars per token (conservative for small models)."""
    return max(1, len(text) // 4)


def total_tokens(messages: list[ChatMessage]) -> int:
    return sum(approx_tokens(m.content) for m in messages)


def should_compact(messages: list[ChatMessage], num_ctx: int = DEFAULT_NUM_CTX) -> bool:
    """True if message history exceeds the compaction threshold.

    Only compacts when there are messages beyond the KEEP_RECENT live window
    that can be summarized away.
    """
    if len(messages) <= KEEP_RECENT:
        return False
    used = total_tokens(messages)
    return used > int(num_ctx * COMPACT_THRESHOLD)


def compact_context(
    messages: list[ChatMessage],
    ollama: Optional[OllamaClient],
    num_ctx: int = DEFAULT_NUM_CTX,
    model: Optional[str] = None,
) -> CompactionResult:
    """Compact older messages into a summary.

    Returns a CompactionResult. If compacted is True, the caller should
    replace messages[0:len-summary] with a single system message containing
    the summary, keeping the last KEEP_RECENT messages verbatim.
    """
    if not should_compact(messages, num_ctx):
        return CompactionResult(
            compacted=False, summary=None, tokens_saved=0,
            remaining_messages=len(messages),
        )

    if len(messages) <= KEEP_RECENT:
        return CompactionResult(
            compacted=False, summary=None, tokens_saved=0,
            remaining_messages=len(messages),
        )

    # Split: old messages to summarize, recent messages to keep verbatim.
    old_messages = messages[:-KEEP_RECENT]
    recent_messages = messages[-KEEP_RECENT:]

    # Build compaction prompt.
    history_text = "\n".join(
        f"[{m.role.upper()}] {m.content}" for m in old_messages
    )
    prompt = (
        "Summarize the following conversation history into a compact running "
        "record. Preserve: the user's objective, decisions made, facts learned, "
        "tool calls and their results, errors encountered, and the current "
        "next step. Be concise but complete — this summary replaces the old "
        "messages. Output ONLY the summary, no preamble.\n\n"
        f"HISTORY:\n{history_text}"
    )

    summary = ""
    if ollama and model:
        try:
            resp = ollama.chat(
                model=model,
                messages=[ChatMessage("system", "You summarize conversation history."),
                          ChatMessage("user", prompt)],
                temperature=0.1,
                num_ctx=num_ctx,
            )
            if isinstance(resp, list):
                summary = "".join(getattr(c, "content", "") or "" for c in resp)
            else:
                summary = getattr(resp, "content", "") or ""
        except OllamaError:
            summary = ""
    if not summary:
        # Fallback: heuristic summary without LLM.
        summary = _heuristic_summary(old_messages)

    if not summary.strip():
        return CompactionResult(
            compacted=False, summary=None, tokens_saved=0,
            remaining_messages=len(messages),
        )

    before_tokens = total_tokens(messages)
    after_tokens = approx_tokens(summary) + total_tokens(recent_messages)

    return CompactionResult(
        compacted=True,
        summary=summary,
        tokens_saved=max(0, before_tokens - after_tokens),
        remaining_messages=KEEP_RECENT + 1,  # summary + recent
    )


def _heuristic_summary(messages: list[ChatMessage]) -> str:
    """Non-LLM fallback: extract key facts from message history."""
    lines: list[str] = []
    for m in messages:
        content = m.content.strip().replace("\n", " ")[:200]
        lines.append(f"{m.role}: {content}")
    return "COMPACTED HISTORY (fallback):\n" + "\n".join(lines[-40:])
