"""LocalPalace tool system — safe, verifiable tool execution for Ollama models.

This module addresses the core failure of naive local-model wrappers:
small local models (Gemma3, CodeLlama, MiMo, Qwen, etc.) either lack native
tool-calling support in external harnesses or hallucinate command outputs.
Here every tool result is REAL — captured from the OS, never simulated.

Built-in harness tools:
  - execute_command : run an allowed shell command (safety policy enforced)
  - read_file       : read a text file (with optional line range)
  - write_file      : write/create a text file (creates parent dirs)
  - edit_file       : surgical search-and-replace edit in an existing file
  - list_directory  : list directory contents
  - find_files      : find files matching a glob pattern
  - search_files    : search text/regex across files in a directory

Every tool call + result can be persisted to the memory palace so the agent
learns from its own execution history.
"""

from __future__ import annotations

import fnmatch
import os
import re
import subprocess
import time
from datetime import datetime
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional


# ──────────────────────────── safety policy ───────────────────────────

# Destructive / dangerous command tokens that are NEVER allowed anywhere.
DENY_TOKENS = (
    "del", "erase", "rm", "rmdir", "rd", "deltree",
    "format", "fdisk", "mkfs", "shutdown", "reboot",
    "halt", "poweroff", "taskkill", "kill", "pkill",
    "reg", "net", "sc", "chmod", "chown", "icacls",
    "remove-item", "stop-process", "clear-content",
)

# Commands that are explicitly allowed (read-only, inspection, dev tooling).
ALLOW_COMMANDS = {
    # Navigation / listing / reading
    "dir", "ls", "cd", "pwd", "echo", "type", "cat", "head", "tail", "wc",
    "tree", "more", "sort", "uniq",
    # PowerShell read-only cmdlets
    "get-childitem", "get-content", "get-location", "get-item",
    "get-process", "get-service", "get-date", "test-path", "select-string",
    "resolve-path", "measure-object",
    # Search / info
    "where", "where.exe", "which", "find", "findstr", "grep", "rg",
    "whoami", "hostname", "systeminfo", "ver", "uname", "date", "env", "printenv",
    # Dev runtimes & tools
    "python", "python3", "py", "pip", "pip3", "pytest", "uvicorn",
    "node", "npm", "npx", "tsc", "vite",
    "git", "ollama",
}

# Path roots that tools may access. Everything outside is denied.
ALLOWED_ROOTS = (
    os.path.expanduser("~"),
    os.getcwd(),
)


class ToolError(RuntimeError):
    """Raised when a tool call is invalid, unsafe, or fails."""


def is_path_allowed(path: str) -> bool:
    """True if path is under one of the allowed roots."""
    abs_path = os.path.abspath(path)
    for root in ALLOWED_ROOTS:
        abs_root = os.path.abspath(root)
        if abs_path == abs_root or abs_path.startswith(abs_root + os.sep):
            return True
    return False


def _split_command_segments(command: str) -> list[str]:
    """Split a shell command on &&, ||, ;, | (outside quotes)."""
    segments: list[str] = []
    cur: list[str] = []
    in_quote: Optional[str] = None
    i = 0
    n = len(command)
    while i < n:
        ch = command[i]
        if in_quote:
            cur.append(ch)
            if ch == in_quote and (i == 0 or command[i - 1] != "\\"):
                in_quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            in_quote = ch
            cur.append(ch)
            i += 1
            continue
        if command[i:i + 2] in ("&&", "||"):
            segments.append("".join(cur).strip())
            cur = []
            i += 2
            continue
        if ch in (";", "|"):
            segments.append("".join(cur).strip())
            cur = []
            i += 1
            continue
        cur.append(ch)
        i += 1
    tail = "".join(cur).strip()
    if tail:
        segments.append(tail)
    return [s for s in segments if s]


def is_command_allowed(command: str) -> bool:
    """True if every segment of the command passes safety policy."""
    stripped = command.strip()
    if not stripped:
        return False

    # Block output redirection into files via shell (> or >>)
    if re.search(r"(?:^|\s)>>?\s*\S+", stripped):
        return False

    segments = _split_command_segments(stripped)
    if not segments:
        return False

    for seg in segments:
        parts = seg.split()
        if not parts:
            continue
        cmd = parts[0].lower().rstrip(".exe")
        if cmd in DENY_TOKENS:
            return False
        # Block dangerous git subcommands (push --force, reset --hard, clean -f)
        if cmd == "git" and len(parts) > 1:
            sub = parts[1].lower()
            if sub in ("push", "clean", "reset", "rebase", "rm"):
                return False
        if cmd not in ALLOW_COMMANDS:
            return False
    return True


# ──────────────────────────── tool schema ─────────────────────────────

@dataclass
class ToolParam:
    name: str
    type: str  # "string", "integer", "boolean"
    description: str
    required: bool = True


@dataclass
class Tool:
    name: str
    description: str
    params: list[ToolParam] = field(default_factory=list)

    def to_ollama_tool(self) -> dict:
        """Render as an Ollama-compatible tool definition (function calling)."""
        properties = {}
        required = []
        for p in self.params:
            properties[p.name] = {
                "type": p.type,
                "description": p.description,
            }
            if p.required:
                required.append(p.name)
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": {
                    "type": "object",
                    "properties": properties,
                    "required": required,
                    "additionalProperties": False,
                },
            },
        }

    def to_prompt(self) -> str:
        """Render as a text description for models without function calling."""
        lines = [f"- {self.name}: {self.description}"]
        for p in self.params:
            req = " (required)" if p.required else " (optional)"
            lines.append(f"    {p.name} ({p.type}){req}: {p.description}")
        return "\n".join(lines)


# ──────────────────────────── built-in tools ──────────────────────────

TOOLS: dict[str, Tool] = {}

TOOLS["get_current_datetime"] = Tool(
    name="get_current_datetime",
    description=(
        "Return the computer's actual current local date, time, timezone, and ISO timestamp. "
        "Use this whenever a task asks for today's/current date, time, or a timestamp; never guess these values."
    ),
    params=[],
)

TOOLS["execute_command"] = Tool(
    name="execute_command",
    description=(
        "Execute a shell command on the local machine and return its stdout/stderr. "
        "Safe inspection & dev commands are allowed (dir, ls, pwd, git status/diff/log, "
        "python, pytest, node, npm, ollama, rg, findstr, etc.). Destructive commands "
        "(del, rm, format, shutdown, etc.) are denied."
    ),
    params=[
        ToolParam("command", "string", "The shell command to execute.", required=True),
        ToolParam("cwd", "string", "Optional working directory (must be under allowed roots).", required=False),
    ],
)

TOOLS["read_file"] = Tool(
    name="read_file",
    description=(
        "Read the contents of a text file (optionally by 1-based line range). "
        "The path must be under an allowed root (home dir or cwd)."
    ),
    params=[
        ToolParam("path", "string", "Absolute or relative path to the file.", required=True),
        ToolParam("start_line", "integer", "1-based start line (optional).", required=False),
        ToolParam("end_line", "integer", "1-based end line inclusive (optional).", required=False),
        ToolParam("max_bytes", "integer", "Maximum bytes to read (default 65536).", required=False),
    ],
)

TOOLS["write_file"] = Tool(
    name="write_file",
    description=(
        "Write text to a file (creates parent directories and overwrites if it exists). "
        "The path must be under an allowed root."
    ),
    params=[
        ToolParam("path", "string", "Absolute or relative path to the file.", required=True),
        ToolParam("content", "string", "Text content to write.", required=True),
    ],
)

TOOLS["edit_file"] = Tool(
    name="edit_file",
    description=(
        "Surgically replace an exact target string in an existing file with replacement text. "
        "Prefer this over write_file when modifying existing files."
    ),
    params=[
        ToolParam("path", "string", "Absolute or relative path to the file.", required=True),
        ToolParam("target", "string", "Exact existing text to replace.", required=True),
        ToolParam("replacement", "string", "New text to substitute in place of target.", required=True),
    ],
)

TOOLS["list_directory"] = Tool(
    name="list_directory",
    description=(
        "List the contents of a directory. Returns file/directory names and sizes."
    ),
    params=[
        ToolParam("path", "string", "Absolute or relative path to the directory (default '.').", required=False),
    ],
)

TOOLS["find_files"] = Tool(
    name="find_files",
    description=(
        "Recursively find files matching a glob pattern (e.g. '*.py', '*.tsx') under a directory."
    ),
    params=[
        ToolParam("pattern", "string", "Filename glob pattern (e.g. '*.py').", required=True),
        ToolParam("path", "string", "Root directory to search (default '.').", required=False),
        ToolParam("limit", "integer", "Maximum results to return (default 100).", required=False),
    ],
)

TOOLS["search_files"] = Tool(
    name="search_files",
    description=(
        "Search for a text or regex pattern inside files under a directory. "
        "Returns matching file paths, line numbers, and lines."
    ),
    params=[
        ToolParam("pattern", "string", "Regex or literal substring to search for.", required=True),
        ToolParam("path", "string", "Directory or file to search (default '.').", required=False),
        ToolParam("glob", "string", "Optional filename filter (e.g. '*.py').", required=False),
        ToolParam("limit", "integer", "Maximum matching lines to return (default 60).", required=False),
    ],
)


# ──────────────────────────── tool execution ──────────────────────────

@dataclass
class ToolResult:
    ok: bool
    output: str
    error: Optional[str] = None
    duration_ms: int = 0
    command: Optional[str] = None


def execute_command(command: str, cwd: Optional[str] = None, timeout: int = 30) -> ToolResult:
    """Execute a shell command and return its real output."""
    start = time.time()
    if not is_command_allowed(command):
        return ToolResult(
            ok=False,
            output="",
            error=f"Command denied by safety policy: {command[:120]}",
            duration_ms=int((time.time() - start) * 1000),
            command=command,
        )

    if cwd is not None and not is_path_allowed(cwd):
        return ToolResult(
            ok=False,
            output="",
            error=f"Working directory not allowed: {cwd}",
            duration_ms=int((time.time() - start) * 1000),
            command=command,
        )

    try:
        if os.name == "nt":
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", command],
                capture_output=True, text=True, timeout=timeout, cwd=cwd,
            )
        else:
            proc = subprocess.run(
                ["sh", "-c", command],
                capture_output=True, text=True, timeout=timeout, cwd=cwd,
            )
        duration = int((time.time() - start) * 1000)
        output = proc.stdout or ""
        if proc.stderr:
            output = (output + "\nSTDERR:\n" + proc.stderr).strip()
        if len(output) > 16000:
            output = output[:16000] + "\n... (truncated)"
        return ToolResult(
            ok=proc.returncode == 0,
            output=output or "(no output)",
            error=None if proc.returncode == 0 else f"exit code {proc.returncode}",
            duration_ms=duration,
            command=command,
        )
    except subprocess.TimeoutExpired:
        return ToolResult(
            ok=False, output="", error=f"Command timed out after {timeout}s",
            duration_ms=int((time.time() - start) * 1000), command=command,
        )
    except FileNotFoundError:
        return ToolResult(
            ok=False, output="", error=f"Shell not found: {command}",
            duration_ms=int((time.time() - start) * 1000), command=command,
        )
    except Exception as exc:  # noqa: BLE001
        return ToolResult(
            ok=False, output="", error=str(exc),
            duration_ms=int((time.time() - start) * 1000), command=command,
        )


def read_file(
    path: str,
    start_line: Optional[int] = None,
    end_line: Optional[int] = None,
    max_bytes: int = 65536,
) -> ToolResult:
    start = time.time()
    if not is_path_allowed(path):
        return ToolResult(
            ok=False, output="", error=f"Path not allowed: {path}",
            duration_ms=int((time.time() - start) * 1000),
        )
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            if start_line is not None or end_line is not None:
                lines = f.readlines()
                s = max(1, start_line or 1)
                e = min(len(lines), end_line or len(lines))
                sliced = lines[s - 1:e]
                numbered = [f"{idx}: {line}" for idx, line in enumerate(sliced, start=s)]
                content = "".join(numbered)[:max_bytes]
            else:
                content = f.read(max_bytes)
        return ToolResult(
            ok=True, output=content,
            duration_ms=int((time.time() - start) * 1000),
        )
    except FileNotFoundError:
        return ToolResult(
            ok=False, output="", error=f"File not found: {path}",
            duration_ms=int((time.time() - start) * 1000),
        )
    except Exception as exc:  # noqa: BLE001
        return ToolResult(
            ok=False, output="", error=str(exc),
            duration_ms=int((time.time() - start) * 1000),
        )


def write_file(path: str, content: str) -> ToolResult:
    start = time.time()
    if not is_path_allowed(path):
        return ToolResult(
            ok=False, output="", error=f"Path not allowed: {path}",
            duration_ms=int((time.time() - start) * 1000),
        )
    try:
        parent = os.path.dirname(os.path.abspath(path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        with open(path, "r", encoding="utf-8") as f:
            verified = f.read()
        if verified != content:
            return ToolResult(
                ok=False, output="", error=f"Read-back verification failed after writing {path}",
                duration_ms=int((time.time() - start) * 1000),
            )
        return ToolResult(
            ok=True, output=f"Wrote and read-back verified {len(content)} characters at {path}",
            duration_ms=int((time.time() - start) * 1000),
        )
    except Exception as exc:  # noqa: BLE001
        return ToolResult(
            ok=False, output="", error=str(exc),
            duration_ms=int((time.time() - start) * 1000),
        )


def edit_file(path: str, target: str, replacement: str) -> ToolResult:
    start = time.time()
    if not is_path_allowed(path):
        return ToolResult(
            ok=False, output="", error=f"Path not allowed: {path}",
            duration_ms=int((time.time() - start) * 1000),
        )
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            content = f.read()
        count = content.count(target)
        if count == 0:
            return ToolResult(
                ok=False, output="",
                error=f"Target text not found in {path}",
                duration_ms=int((time.time() - start) * 1000),
            )
        new_content = content.replace(target, replacement)
        with open(path, "w", encoding="utf-8") as f:
            f.write(new_content)
        with open(path, "r", encoding="utf-8") as f:
            verified = f.read()
        if verified != new_content:
            return ToolResult(
                ok=False, output="", error=f"Read-back verification failed after editing {path}",
                duration_ms=int((time.time() - start) * 1000),
            )
        return ToolResult(
            ok=True, output=f"Replaced {count} occurrence(s) and read-back verified {path}",
            duration_ms=int((time.time() - start) * 1000),
        )
    except FileNotFoundError:
        return ToolResult(
            ok=False, output="", error=f"File not found: {path}",
            duration_ms=int((time.time() - start) * 1000),
        )
    except Exception as exc:  # noqa: BLE001
        return ToolResult(
            ok=False, output="", error=str(exc),
            duration_ms=int((time.time() - start) * 1000),
        )


def list_directory(path: str = ".") -> ToolResult:
    start = time.time()
    if not is_path_allowed(path):
        return ToolResult(
            ok=False, output="", error=f"Path not allowed: {path}",
            duration_ms=int((time.time() - start) * 1000),
        )
    try:
        entries = []
        with os.scandir(path) as it:
            for entry in it:
                entries.append({
                    "name": entry.name,
                    "is_dir": entry.is_dir(),
                    "size": entry.stat().st_size if entry.is_file() else 0,
                })
        entries.sort(key=lambda e: (not e["is_dir"], e["name"].lower()))
        lines = []
        for e in entries:
            marker = "[DIR] " if e["is_dir"] else "[FILE]"
            lines.append(
                f"{marker}{e['name']} ({e['size']} bytes)"
                if not e["is_dir"] else f"{marker}{e['name']}"
            )
        return ToolResult(
            ok=True, output="\n".join(lines) or "(empty)",
            duration_ms=int((time.time() - start) * 1000),
        )
    except FileNotFoundError:
        return ToolResult(
            ok=False, output="", error=f"Directory not found: {path}",
            duration_ms=int((time.time() - start) * 1000),
        )
    except Exception as exc:  # noqa: BLE001
        return ToolResult(
            ok=False, output="", error=str(exc),
            duration_ms=int((time.time() - start) * 1000),
        )


_SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist"}


def find_files(pattern: str, path: str = ".", limit: int = 100) -> ToolResult:
    start = time.time()
    if not is_path_allowed(path):
        return ToolResult(
            ok=False, output="", error=f"Path not allowed: {path}",
            duration_ms=int((time.time() - start) * 1000),
        )
    matches: list[str] = []
    try:
        for root, dirs, files in os.walk(path):
            dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS)
            for name in sorted(files):
                if fnmatch.fnmatch(name.lower(), pattern.lower()):
                    matches.append(os.path.join(root, name))
                    if len(matches) >= limit:
                        break
            if len(matches) >= limit:
                break
        return ToolResult(
            ok=True,
            output="\n".join(matches) or "(no matches)",
            duration_ms=int((time.time() - start) * 1000),
        )
    except Exception as exc:  # noqa: BLE001
        return ToolResult(
            ok=False, output="", error=str(exc),
            duration_ms=int((time.time() - start) * 1000),
        )


def search_files(
    pattern: str,
    path: str = ".",
    glob: Optional[str] = None,
    limit: int = 60,
) -> ToolResult:
    start = time.time()
    if not is_path_allowed(path):
        return ToolResult(
            ok=False, output="", error=f"Path not allowed: {path}",
            duration_ms=int((time.time() - start) * 1000),
        )
    try:
        regex = re.compile(pattern, re.IGNORECASE)
    except re.error:
        regex = re.compile(re.escape(pattern), re.IGNORECASE)

    hits: list[str] = []
    try:
        targets: list[str] = []
        if os.path.isfile(path):
            targets = [path]
        else:
            for root, dirs, files in os.walk(path):
                dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS)
                for name in sorted(files):
                    if glob and not fnmatch.fnmatch(name.lower(), glob.lower()):
                        continue
                    targets.append(os.path.join(root, name))

        for fpath in targets:
            if len(hits) >= limit:
                break
            try:
                with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
                    for lineno, line in enumerate(f, 1):
                        if regex.search(line):
                            hits.append(f"{fpath}:{lineno}: {line.rstrip()[:200]}")
                            if len(hits) >= limit:
                                break
            except OSError:
                continue

        return ToolResult(
            ok=True,
            output="\n".join(hits) or "(no matches)",
            duration_ms=int((time.time() - start) * 1000),
        )
    except Exception as exc:  # noqa: BLE001
        return ToolResult(
            ok=False, output="", error=str(exc),
            duration_ms=int((time.time() - start) * 1000),
        )


# ──────────────────────────── dispatch ────────────────────────────────

TOOL_IMPLS = {
    "get_current_datetime": lambda **kw: _current_datetime(),
    "execute_command": lambda **kw: execute_command(**kw),
    "read_file": lambda **kw: read_file(**kw),
    "write_file": lambda **kw: write_file(**kw),
    "edit_file": lambda **kw: edit_file(**kw),
    "list_directory": lambda **kw: list_directory(**kw),
    "find_files": lambda **kw: find_files(**kw),
    "search_files": lambda **kw: search_files(**kw),
}


def _current_datetime() -> ToolResult:
    current = datetime.now().astimezone()
    return ToolResult(
        ok=True,
        output=(
            f"Local date: {current.date().isoformat()}\n"
            f"Local time: {current.strftime('%H:%M:%S')}\n"
            f"Timezone: {current.tzname() or 'unknown'} (UTC{current.strftime('%z')})\n"
            f"ISO timestamp: {current.isoformat(timespec='seconds')}"
        ),
    )


def call_tool(name: str, arguments: dict[str, Any]) -> ToolResult:
    """Dispatch a tool call by name with validated arguments."""
    if name not in TOOLS:
        return ToolResult(ok=False, output="", error=f"Unknown tool: {name}")
    tool = TOOLS[name]
    for p in tool.params:
        if p.required and p.name not in arguments:
            return ToolResult(
                ok=False, output="",
                error=f"Missing required parameter: {p.name}",
            )
    impl = TOOL_IMPLS[name]
    try:
        return impl(**arguments)
    except TypeError as exc:
        return ToolResult(ok=False, output="", error=f"Bad arguments: {exc}")


def list_tool_schemas() -> list[dict]:
    """Return Ollama-compatible tool schemas for all registered tools."""
    return [t.to_ollama_tool() for t in TOOLS.values()]


def format_tool_prompt() -> str:
    """Return a human-readable tool list for models without function calling."""
    lines = ["Available tools:"]
    for t in TOOLS.values():
        lines.append(t.to_prompt())
    return "\n".join(lines)
