"""LocalPalace harness engine.

Orchestrates the agent + tools + compactor + memory palace into a complete
local agent system. This is the answer to the Gemma3 conversation's core
complaint: small Ollama models (Gemma3, CodeLLama) are rejected by harnesses
like OpenCode for "no tool support" and hallucinate command outputs. Here:

  - Every tool result is REAL (captured from the OS, never simulated)
  - Context compaction prevents the 4k token cap from killing tasks
  - Retry/backoff ensures the agent never stops before completion
  - Everything is persisted to the memory palace for learning

Usage:
    python -m localpalace harness run "your objective here"
    python -m localpalace harness tools          # list available tools
    python -m localpalace harness task <id>      # view a past task's results
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

from .store import open_store, Store, Message
from .ollama_client import OllamaClient, OllamaError
from .memory import Memory
from .agent import Agent, MAX_ITERATIONS
from .governance import tune_for_model
from .tools import list_tool_schemas, format_tool_prompt, TOOLS


@dataclass
class HarnessTask:
    id: int
    objective: str
    status: str  # "pending", "running", "completed", "failed"
    created_at: float
    completed_at: Optional[float] = None
    result: Optional[str] = None
    iterations: int = 0


class Harness:
    """Top-level harness: run tasks, manage tools, inspect history."""

    def __init__(self, store: Store, ollama: OllamaClient,
                 model: Optional[str] = None, num_ctx: Optional[int] = None):
        self.store = store
        self.ollama = ollama
        self.memory = Memory(store, ollama)
        chosen_model = model or self._pick_default_model()
        tuned = tune_for_model(model=chosen_model, requested_ctx=num_ctx)
        self.model = tuned.model or chosen_model
        self.num_ctx = tuned.num_ctx

    def _pick_default_model(self) -> str:
        tags = self.ollama.tags()
        if not tags:
            raise OllamaError(
                "No Ollama models found. Run: ollama pull <model>"
            )
        return tags[0].name

    # ── run ──────────────────────────────────────────────────────────

    def run(
        self,
        objective: str,
        on_event: Optional[Callable[[str, str], None]] = None,
    ) -> HarnessTask:
        """Run the agent to completion on the objective."""
        convo = self.store.create_conversation(objective[:80])
        task = HarnessTask(
            id=convo.id, objective=objective, status="running",
            created_at=time.time(),
        )
        if on_event is None:
            print(f"[harness] Task {task.id}: {objective}")
            print(f"[harness] Model: {self.model}  num_ctx: {self.num_ctx}")
            print(f"[harness] Tools: {', '.join(sorted(TOOLS))}")
            print()

        agent = Agent(
            store=self.store, ollama=self.ollama, model=self.model,
            memory=self.memory, num_ctx=self.num_ctx,
            on_event=on_event,
        )
        agent.conversation_id = convo.id

        start = time.time()
        try:
            result = agent.run(objective, conversation_id=convo.id)
            task.status = "completed"
            task.result = result
            task.completed_at = time.time()
            task.iterations = int((task.completed_at - start) * 10)  # rough
            if on_event is None:
                print()
                print("=" * 60)
                print("FINAL ANSWER:")
                print(result)
                print("=" * 60)
                print(f"[harness] Task {task.id} completed in {task.completed_at - start:.1f}s")
        except Exception as exc:  # noqa: BLE001
            task.status = "failed"
            task.completed_at = time.time()
            if on_event is None:
                print(f"[harness] Task {task.id} FAILED: {exc}", file=sys.stderr)
            raise
        return task

    # ── tools ────────────────────────────────────────────────────────

    def list_tools(self) -> None:
        print("Available harness tools:")
        for name, tool in sorted(TOOLS.items()):
            print(f"  {name}: {tool.description}")
        print()
        print("Safety policy: destructive commands (del, rm, format, "
              "shutdown, etc.) are denied. File access is restricted to your "
              "home directory and the current working directory.")

    # ── inspect ──────────────────────────────────────────────────────

    def task(self, task_id: int) -> Optional[HarnessTask]:
        """Show a past task's conversation history."""
        convo = self.store.get_conversation(task_id)
        if convo is None:
            print(f"No task with id={task_id}")
            return None
        msgs = self.store.list_messages(task_id)
        print(f"Task {task_id}: {convo.title}")
        print(f"  Created: {convo.created_at}  Updated: {convo.updated_at}")
        print(f"  Messages: {len(msgs)}")
        print("-" * 60)
        for m in msgs:
            prefix = m.role.upper()
            content = m.content.replace("\n", " ")[:160]
            print(f"  [{prefix}] {content}")
        return HarnessTask(
            id=convo.id, objective=convo.title or "", status="completed",
            created_at=convo.created_at, completed_at=convo.updated_at,
        )

    def list_tasks(self, limit: int = 20) -> None:
        convs = self.store.list_conversations(limit=limit)
        if not convs:
            print("No tasks found.")
            return
        print("Recent harness tasks:")
        for c in convs:
            msgs = self.store.list_messages(c.id)
            n_tool = sum(1 for m in msgs if "TOOL CALL" in m.content)
            print(f"  id={c.id}  msgs={len(msgs)}  tool_calls={n_tool}  "
                  f"title='{c.title}'")


# ──────────────────────────── CLI ────────────────────────────────────

def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="localpalace harness",
        description="LocalPalace agent harness for local Ollama models",
    )
    sub = parser.add_subparsers(dest="command")

    p_run = sub.add_parser("run", help="Run the agent on an objective")
    p_run.add_argument("objective", help="Task objective")
    p_run.add_argument("--model", default=None, help="Ollama model name")
    p_run.add_argument("--num-ctx", type=int, default=4096,
                       help="Context window size (default 4096)")

    p_tools = sub.add_parser("tools", help="List available tools")

    p_task = sub.add_parser("task", help="View a past task")
    p_task.add_argument("id", type=int, help="Task ID")

    p_list = sub.add_parser("list", help="List recent tasks")
    p_list.add_argument("--limit", type=int, default=20)

    return parser


def harness_main(argv: Optional[list[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    store = open_store()
    ollama = OllamaClient()
    try:
        harness = Harness(store, ollama)
        if args.command == "run":
            h = Harness(store, ollama, model=args.model, num_ctx=args.num_ctx)
            h.run(args.objective)
        elif args.command == "tools":
            harness.list_tools()
        elif args.command == "task":
            harness.task(args.id)
        elif args.command == "list":
            harness.list_tasks(limit=args.limit)
        else:
            parser.print_help()
            return 1
    except OllamaError as exc:
        print(f"Ollama error: {exc}", file=sys.stderr)
        return 2
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    sys.exit(harness_main())
