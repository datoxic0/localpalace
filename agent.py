"""LocalPalace agent — Hybrid Native Tool-Calling + Text ReAct loop for Ollama.

Architecture matches OpenCode / DeepSeek Harness / Antigravity:
  1. Native Ollama function calling (`tools=[...]`) for models that support it
     (MiMo, Qwen, Llama 3.1+, Mistral, etc.) — reads `message.tool_calls` and
     `message.thinking`, feeds `"role": "tool"` results back cleanly.
  2. Automatic Text ReAct fallback (`ACTION:` / `INPUT:` / `FINAL ANSWER:`) for
     older/smaller local models (Gemma3, CodeLlama, etc.) that return
     "does not support tools".
  3. Direct conversational answers in 1 turn when no tool is needed.
  4. Real OS tool execution (never simulated) + retry/backoff + context compaction.
"""

from __future__ import annotations

import json
import os
import platform
import re
import time
from datetime import datetime, timedelta
from dataclasses import dataclass
from typing import Any, Callable, Optional

from .ollama_client import OllamaClient, OllamaError, ChatMessage, ChatResponse
from .store import Store
from .memory import Memory
from .tools import call_tool, format_tool_prompt, list_tool_schemas, ToolResult
from .compactor import should_compact, compact_context, DEFAULT_NUM_CTX
from .governance import STRICT_TRUTH_PROMPT, build_governor_prompt, tune_for_model


EventCallback = Callable[[str, str], None]

MAX_TOOL_RETRIES = 3
TOOL_BACKOFF_BASE = 1.0
MAX_ITERATIONS = 40
MAX_NUDGES = 2


@dataclass
class ToolCall:
    name: str
    arguments: dict
    result: Optional[ToolResult] = None
    attempts: int = 0


@dataclass
class AgentTurn:
    iteration: int
    thought: str
    action: Optional[str]
    action_input: Optional[dict]
    tool_calls: list[ToolCall]
    observation: str
    complete: bool


_NATIVE_SYSTEM_TEMPLATE = """\
You are LocalPalace — an autonomous AI agent running locally via Ollama.
Environment:
  - OS: {os_name}
  - Working Directory: {cwd}
  - Home Directory: {home}

You have REAL OS tools (`execute_command`, `read_file`, `write_file`, `edit_file`,
`list_directory`, `find_files`, `search_files`). Every tool result comes from the
actual computer, never simulated.

Rules:
- Use tools whenever the user asks you to inspect files, run commands, search code,
  or modify files. Never guess or fabricate file contents or command output.
- Treat facts available from tools as tool-only facts. For today's/current date, time,
  or timestamps, call `get_current_datetime` and copy its values; never use model memory.
- Before writing current date/time claims, ensure the date, local time, and requested
  timestamp match the machine clock. If validation rejects them, refresh the clock tool.
- After write_file or edit_file, rely on its read-back verification before claiming success.
- For simple conversational messages that need no tools, answer directly.
- If a tool fails, inspect the error, fix the arguments, and retry.
- When the task is complete, present a clear, concise final answer based strictly
  on the observed tool outputs.
"""

_REACT_SYSTEM_TEMPLATE = """\
You are LocalPalace — an autonomous AI agent running locally via Ollama.
Environment:
  - OS: {os_name}
  - Working Directory: {cwd}
  - Home Directory: {home}

You have access to real OS tools: every tool result comes from the actual
computer, never simulated.

RESPONSE FORMAT — follow this EXACTLY:

For simple questions or conversational messages that require NO tool:
  FINAL ANSWER: <your answer here>

For tasks that need tools, use this loop:
  THOUGHT: <your reasoning about what to do next>
  ACTION: <tool_name>
  INPUT: <json object with tool arguments>

After you receive an OBSERVATION, continue with ACTION/INPUT or FINAL ANSWER.

{tool_prompt}

FACT ACCURACY: For facts available through a tool (especially current date/time, files,
command output, and device state), call the relevant tool and use its output as the
source of truth. Never fill gaps with training memory. If you cannot verify a fact,
say so rather than writing a guess. For current date/time file edits, use
get_current_datetime and correct any write rejected by the machine-clock validator.
"""


def _current_time_requirements(objective: str) -> tuple[bool, bool, bool]:
    text = objective.lower().replace("’", "'")
    refers_to_now = bool(re.search(r"\b(today(?:'s)?|current|right now|now)\b", text))
    wants_date = refers_to_now and bool(re.search(r"\bdate\b", text))
    wants_time = refers_to_now and bool(re.search(r"\btime\b", text))
    wants_timestamp = refers_to_now and bool(re.search(r"\btimestamp\b", text))
    return wants_date, wants_time, wants_timestamp


def _validate_current_time_content(objective: str, content: str, now: Optional[datetime] = None) -> Optional[str]:
    wants_date, wants_time, wants_timestamp = _current_time_requirements(objective)
    if not (wants_date or wants_time or wants_timestamp):
        return None
    current = now or datetime.now().astimezone()
    date_match = re.search(r"(?im)^\s*(?:date|today(?:'s)? date)\s*:\s*(\d{4}-\d{2}-\d{2})\b", content)
    time_match = re.search(r"(?im)^\s*time\s*:\s*(\d{1,2}:\d{2}(?::\d{2})?)\b", content)
    timestamp_match = re.search(r"(?im)^\s*timestamp\s*:\s*(\S+)\s*$", content)

    if wants_date:
        if not date_match:
            return "The request requires today's date. Include a `Date: YYYY-MM-DD` line using the latest get_current_datetime tool result."
        if date_match.group(1) != current.date().isoformat():
            return f"Refusing to write an incorrect current date. The machine date is {current.date().isoformat()}, but the proposed date is {date_match.group(1)}. Call get_current_datetime and correct the content."

    if wants_time:
        if not time_match:
            return "The request requires the current local time. Include a `Time: HH:MM:SS` line using the latest get_current_datetime tool result."
        value = time_match.group(1)
        fmt = "%H:%M:%S" if value.count(":") == 2 else "%H:%M"
        try:
            candidate_time = datetime.strptime(value, fmt).time()
            candidate = datetime.combine(current.date(), candidate_time, tzinfo=current.tzinfo)
        except ValueError:
            return "The proposed time is invalid. Call get_current_datetime and use its time exactly."
        if abs((current - candidate).total_seconds()) > 300:
            return f"Refusing to write a stale or incorrect current time. The machine time is {current.strftime('%H:%M:%S %Z')}; proposed time {value} differs by more than five minutes. Call get_current_datetime again."

    if wants_timestamp:
        if not timestamp_match:
            return "The request requires a timestamp. Include `Timestamp:` with the ISO timestamp returned by get_current_datetime."
        try:
            proposed = datetime.fromisoformat(timestamp_match.group(1).replace("Z", "+00:00"))
        except ValueError:
            return "The proposed timestamp is not valid ISO 8601. Call get_current_datetime and copy its ISO timestamp."
        if proposed.tzinfo is None:
            return "The timestamp must include its timezone offset. Copy the timezone-aware ISO timestamp from get_current_datetime."
        proposed_local = proposed.astimezone(current.tzinfo)
        if abs((current - proposed_local).total_seconds()) > 300:
            return f"Refusing to write a stale or incorrect timestamp. The machine time is {current.isoformat(timespec='seconds')}; call get_current_datetime again and copy its ISO timestamp."

    return None


def _execute_agent_tool(name: str, arguments: dict[str, Any], objective: str) -> ToolResult:
    wants_current_time = any(_current_time_requirements(objective))
    if name in ("write_file", "edit_file") and wants_current_time:
        candidate = arguments.get("content") if name == "write_file" else arguments.get("replacement")
        problem = _validate_current_time_content(objective, str(candidate or ""))
        if problem:
            return ToolResult(ok=False, output="", error=problem)
    if name == "execute_command" and wants_current_time:
        command = str(arguments.get("command") or "")
        if re.search(r"(?i)(?:>>?\s*\S|\b(?:set-content|add-content|out-file|writealltext|write_text|write_bytes|tee-object)\b|\bopen\s*\([^\n]*(?:['\"]w|['\"]a))", command):
            return ToolResult(ok=False, output="", error="For a task that writes today's date or time, use write_file or edit_file so Loam can validate the clock values before changing the file.")
    return call_tool(name, arguments)


def _extract_json_object(text: str, start_idx: int) -> dict:
    """Extract the first balanced JSON object starting at or after start_idx."""
    brace_start = text.find("{", start_idx)
    if brace_start == -1:
        return {}
    depth = 0
    in_str = False
    escape = False
    for i in range(brace_start, len(text)):
        ch = text[i]
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                candidate = text[brace_start:i + 1]
                try:
                    parsed = json.loads(candidate)
                    return parsed if isinstance(parsed, dict) else {}
                except json.JSONDecodeError:
                    return {}
    return {}


def _coerce_args(raw_args: Any) -> dict[str, Any]:
    if isinstance(raw_args, dict):
        return raw_args
    if isinstance(raw_args, str):
        try:
            parsed = json.loads(raw_args)
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            return {}
    return {}


class Agent:
    """Agent that runs a task via Native Tool Calling or ReAct fallback."""

    def __init__(
        self,
        store: Store,
        ollama: OllamaClient,
        model: str,
        memory: Optional[Memory] = None,
        num_ctx: Optional[int] = None,
        on_event: Optional[EventCallback] = None,
    ):
        self.store = store
        self.ollama = ollama
        self.model = model
        self.memory = memory or Memory(store, ollama)
        self.tuned = tune_for_model(model=model, requested_ctx=num_ctx)
        self.num_ctx = self.tuned.num_ctx
        self.on_event = on_event
        self.conversation_id: Optional[int] = None
        self._native_tools: Optional[bool] = None  # auto-detected per model

    def _emit(self, kind: str, line: str) -> None:
        if self.on_event is not None:
            try:
                self.on_event(kind, line)
            except Exception:
                pass

    # ── public API ─────────────────────────────────────────────────────

    def run(self, objective: str, conversation_id: Optional[int] = None) -> str:
        """Run the agent to completion on the given objective."""
        if conversation_id is not None:
            self.conversation_id = conversation_id
        else:
            convo = self.store.create_conversation(objective[:80])
            self.conversation_id = convo.id

        # Seed session messages from recent conversation history (excluding
        # empty/nudge artifacts) so multi-turn chats keep context cleanly.
        prior = self.store.list_messages(self.conversation_id, limit=40)
        session_msgs: list[ChatMessage] = []
        for m in prior:
            if m.role in ("user", "assistant") and m.content.strip():
                if "No ACTION or FINAL ANSWER detected" in m.content:
                    continue
                session_msgs.append(ChatMessage(m.role, m.content))

        # Avoid duplicating the objective if the caller already persisted it
        if not session_msgs or session_msgs[-1].role != "user" or session_msgs[-1].content != objective:
            self.store.add_message(
                self.conversation_id, "user",
                f"TASK OBJECTIVE: {objective}",
                model=self.model,
            )
            session_msgs.append(ChatMessage("user", objective))

        env_vars = {
            "os_name": f"{platform.system()} {platform.release()}",
            "cwd": os.getcwd(),
            "home": os.path.expanduser("~"),
        }
        tool_schemas = list_tool_schemas()
        dart_level, governor_block = build_governor_prompt(objective)
        governance_suffix = (
            f"\n{STRICT_TRUTH_PROMPT}\n"
            f"{self.tuned.to_prompt_block()}\n\n"
            f"{governor_block}"
        )
        if any(_current_time_requirements(objective)):
            clock_call = ToolCall(name="get_current_datetime", arguments={}, attempts=1)
            self._emit("info", "[tool] get_current_datetime({})")
            clock_call.result = call_tool("get_current_datetime", {})
            if not clock_call.result.ok:
                raise RuntimeError(f"Could not verify the machine clock: {clock_call.result.error or clock_call.result.output}")
            self._emit("ok", f"[result ok · {clock_call.result.duration_ms}ms]\n  {clock_call.result.output.replace(chr(10), chr(10) + '  ')}")
            verified_clock = f"VERIFIED MACHINE CLOCK (get_current_datetime tool result; copy exact values):\n{clock_call.result.output}"
            session_msgs.append(ChatMessage("system", verified_clock))
            self._persist_turn(AgentTurn(
                iteration=0, thought="", action=clock_call.name,
                action_input={}, tool_calls=[clock_call],
                observation=clock_call.result.output, complete=False,
            ))
        self._emit(
            "info",
            f"[tuner] RAM {self.tuned.total_ram_gb:.1f}GB (budget {self.tuned.inference_budget_gb:.1f}GB) "
            f"| num_ctx={self.num_ctx} | StrictTruth=ON | Governor DART={dart_level}",
        )

        nudge_count = 0
        iterations = 0
        last_thought = ""

        while iterations < MAX_ITERATIONS:
            iterations += 1
            self._emit("info", f"[step {iterations}] Thinking ({self.model})...")

            # Compact session_msgs if approaching context limit
            if should_compact(session_msgs, self.num_ctx):
                res = compact_context(session_msgs, self.ollama, self.num_ctx, self.model)
                if res.compacted and res.summary:
                    keep_count = max(1, res.remaining_messages - 1)
                    session_msgs = [
                        ChatMessage("system", f"COMPACTED HISTORY: {res.summary}"),
                    ] + session_msgs[-keep_count:]
                    self._compact_and_persist(session_msgs)

            use_native = self._native_tools is not False
            if use_native:
                sys_prompt = _NATIVE_SYSTEM_TEMPLATE.format(**env_vars) + governance_suffix
                try:
                    resp = self._chat_with_retry(
                        [ChatMessage("system", sys_prompt)] + session_msgs,
                        tools=tool_schemas,
                    )
                    self._native_tools = True
                except OllamaError as exc:
                    err_low = str(exc).lower()
                    if "does not support tools" in err_low or "tool" in err_low and exc.status == 400:
                        self._native_tools = False
                        self._emit("info", f"[info] {self.model} lacks native tools; using text ReAct mode.")
                        use_native = False
                    else:
                        raise
            if not use_native:
                sys_prompt = _REACT_SYSTEM_TEMPLATE.format(
                    **env_vars, tool_prompt=format_tool_prompt(),
                ) + governance_suffix
                if nudge_count > 0:
                    sys_prompt += (
                        "\n\nIMPORTANT: Output EITHER `FINAL ANSWER: <answer>` OR "
                        "`ACTION: <tool_name>` + `INPUT: <json>`."
                    )
                resp = self._chat_with_retry(
                    [ChatMessage("system", sys_prompt)] + session_msgs,
                    tools=None,
                )

            if resp.thinking:
                last_thought = resp.thinking.strip()
                self._emit("info", f"THOUGHT: {last_thought}")

            # ── Native tool calls branch ───────────────────────────────
            if use_native and resp.tool_calls:
                nudge_count = 0
                if resp.content.strip():
                    self._emit("info", resp.content.strip())

                session_msgs.append(
                    ChatMessage(
                        role="assistant",
                        content=resp.content or "",
                        tool_calls=resp.tool_calls,
                    )
                )

                executed: list[ToolCall] = []
                for tc_raw in resp.tool_calls:
                    fn = tc_raw.get("function") or {}
                    name = fn.get("name", "")
                    args = _coerce_args(fn.get("arguments"))
                    self._emit("info", f"[tool] {name}({json.dumps(args)})")
                    result = _execute_agent_tool(name, args, objective)
                    executed.append(ToolCall(name=name, arguments=args, result=result, attempts=1))

                    if result.ok:
                        preview = result.output[:400].replace("\n", "\n  ")
                        self._emit("ok", f"[result ok · {result.duration_ms}ms]\n  {preview}")
                        tool_text = result.output
                    else:
                        self._emit("err", f"[tool error] {result.error}")
                        tool_text = f"ERROR: {result.error}\n{result.output}".strip()

                    session_msgs.append(
                        ChatMessage(
                            role="tool",
                            content=tool_text[:8000],
                            tool_name=name,
                        )
                    )

                self._persist_turn(
                    AgentTurn(
                        iteration=iterations,
                        thought=resp.thinking or resp.content,
                        action=executed[0].name if executed else None,
                        action_input=executed[0].arguments if executed else None,
                        tool_calls=executed,
                        observation=session_msgs[-1].content,
                        complete=False,
                    )
                )
                continue

            # ── Native mode with no tool_calls ─────────────────────────
            if use_native:
                content = resp.content.strip()
                if content:
                    self._persist_turn(
                        AgentTurn(
                            iteration=iterations,
                            thought=resp.thinking,
                            action=None, action_input=None,
                            tool_calls=[], observation=content, complete=True,
                        )
                    )
                    return content

                # Both content and tool_calls empty (thinking-only stop)
                nudge_count += 1
                if nudge_count >= MAX_NUDGES:
                    return last_thought or "Model returned an empty response."
                self._emit("info", "[nudge] Model stopped after thinking; prompting for tool call or answer...")
                session_msgs.append(
                    ChatMessage("user", "Please call a tool to proceed or provide your final response.")
                )
                continue

            # ── Text ReAct fallback branch ─────────────────────────────
            thought, action, action_input, final_answer = self._parse_response(resp.content or "")
            thought_only = re.split(
                r"\n(?:ACTION|FINAL\s+ANSWER|TOOL)\s*:",
                thought, flags=re.IGNORECASE,
            )[0].strip()
            if thought_only and not resp.thinking:
                last_thought = thought_only
                self._emit("info", thought_only)

            if final_answer is not None:
                self._persist_turn(
                    AgentTurn(
                        iteration=iterations, thought=thought,
                        action=None, action_input=None, tool_calls=[],
                        observation=final_answer, complete=True,
                    )
                )
                return final_answer

            if action is None:
                nudge_count += 1
                if nudge_count >= MAX_NUDGES:
                    cleaned = re.sub(r"^THOUGHT:\s*", "", last_thought, flags=re.IGNORECASE).strip()
                    return cleaned or "Model did not produce a tool call or answer."
                self._emit("info", "[nudge] No ACTION or FINAL ANSWER detected; prompting model...")
                session_msgs.append(ChatMessage("assistant", resp.content or resp.thinking or ""))
                session_msgs.append(ChatMessage(
                    "user",
                    "Please either call a tool (`ACTION: <name>` + `INPUT: {...}`) "
                    "or give `FINAL ANSWER: <your answer>`.",
                ))
                continue

            nudge_count = 0
            tc = ToolCall(name=action, arguments=action_input or {}, attempts=1)
            self._emit("info", f"[tool] {tc.name}({json.dumps(tc.arguments)})")
            result = _execute_agent_tool(tc.name, tc.arguments, objective)
            tc.result = result
            if result.ok:
                preview = result.output[:400].replace("\n", "\n  ")
                self._emit("ok", f"[result ok · {result.duration_ms}ms]\n  {preview}")
                obs = f"OBSERVATION ({tc.name} OK):\n{result.output[:8000]}"
            else:
                self._emit("err", f"[tool error] {result.error}")
                obs = f"OBSERVATION ({tc.name} FAILED): {result.error}\n{result.output[:500]}"

            session_msgs.append(ChatMessage("assistant", resp.content or ""))
            session_msgs.append(ChatMessage("user", obs))
            self._persist_turn(
                AgentTurn(
                    iteration=iterations, thought=thought,
                    action=tc.name, action_input=tc.arguments,
                    tool_calls=[tc], observation=obs, complete=False,
                )
            )

        return last_thought or f"Agent reached max iterations ({MAX_ITERATIONS})."

    # ── parsing (ReAct fallback) ───────────────────────────────────────

    def _parse_response(
        self, text: str
    ) -> tuple[str, Optional[str], Optional[dict], Optional[str]]:
        thought = text.strip()

        fa_match = re.search(
            r"FINAL\s+ANSWER\s*:\s*(.*)",
            text, re.IGNORECASE | re.DOTALL,
        )
        if fa_match:
            final = fa_match.group(1).strip()
            final = re.split(r"\n(?:ACTION|THOUGHT)\s*:", final, flags=re.IGNORECASE)[0].strip()
            return thought, None, None, final

        action_match = re.search(
            r"ACTION\s*:\s*(\w+)\s*(?:\n+\s*INPUT\s*:\s*(?:```(?:json)?\s*)?)?(\{)",
            text, re.IGNORECASE,
        )
        if action_match:
            name = action_match.group(1).strip()
            args = _extract_json_object(text, action_match.start(2))
            return thought, name, args, None

        bare_action = re.search(
            r"^\s*ACTION\s*:\s*(\w+)\s*$",
            text, re.IGNORECASE | re.MULTILINE,
        )
        if bare_action:
            return thought, bare_action.group(1).strip(), {}, None

        tool_match = re.search(
            r"TOOL\s*:\s*(\w+)\s*(\{)",
            text, re.IGNORECASE,
        )
        if tool_match:
            name = tool_match.group(1).strip()
            args = _extract_json_object(text, tool_match.start(2))
            return thought, name, args, None

        return thought, None, None, None

    # ── chat with retry ─────────────────────────────────────────────────

    def _chat_with_retry(
        self,
        messages: list[ChatMessage],
        tools: Optional[list[dict[str, Any]]] = None,
    ) -> ChatResponse:
        """Call Ollama chat, compacting once on context-length errors."""
        try:
            return self.ollama.chat(
                model=self.model,
                messages=messages,
                stream=False,
                temperature=0.0,
                num_ctx=self.num_ctx,
                tools=tools,
            )
        except OllamaError as exc:
            if "context" in str(exc).lower() or "token" in str(exc).lower():
                result = compact_context(messages, self.ollama, self.num_ctx, self.model)
                if result.compacted and result.summary:
                    keep_count = max(1, result.remaining_messages - 1)
                    compressed = [
                        ChatMessage("system", f"COMPACTED HISTORY: {result.summary}"),
                    ] + messages[-keep_count:]
                    return self.ollama.chat(
                        model=self.model,
                        messages=compressed,
                        stream=False,
                        temperature=0.0,
                        num_ctx=self.num_ctx,
                        tools=tools,
                    )
            raise

    # ── persistence ─────────────────────────────────────────────────────

    def _persist_turn(self, turn: AgentTurn) -> None:
        if self.conversation_id is None:
            return
        parts = []
        if turn.thought:
            raw = re.sub(r"^THOUGHT:\s*", "", turn.thought, flags=re.IGNORECASE).strip()
            parts.append(f"THOUGHT: {raw}")
        for tc in turn.tool_calls:
            parts.append(f"TOOL CALL: {tc.name} {json.dumps(tc.arguments)}")
            if tc.result:
                status = "OK" if tc.result.ok else "FAIL"
                parts.append(f"TOOL RESULT ({status}): {tc.result.output[:800]}")
                if tc.result.error:
                    parts.append(f"TOOL ERROR: {tc.result.error}")
        # The final answer has to be persisted too, or the completed answer
        # never reaches the conversation (native mode often has no thought and
        # no tool calls, so `parts` was empty and nothing was written).
        if turn.complete and turn.observation:
            parts.append(turn.observation.strip())
        if parts:
            self.store.add_message(
                self.conversation_id, "assistant",
                "\n".join(parts), model=self.model,
            )

    def _compact_and_persist(self, messages: list[ChatMessage]) -> None:
        if self.conversation_id is None:
            return
        result = compact_context(messages, self.ollama, self.num_ctx, self.model)
        if result.compacted and result.summary:
            self.store.add_message(
                self.conversation_id, "system",
                f"COMPACTION: {result.summary}",
            )


def iterations_count(conversation_id: Optional[int], store: Store) -> int:
    if conversation_id is None:
        return 0
    msgs = store.list_messages(conversation_id, limit=500)
    return sum(1 for m in msgs if m.role == "assistant")
