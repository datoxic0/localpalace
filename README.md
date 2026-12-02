# LocalPalace

Unified local AI tool: memory + inference for Ollama models. All offline, zero API required.

LocalPalace combines a **MemPalace-style memory system** (wings → rooms → drawers) with **hardware-aware Ollama inference** (KV-cache budgeting) and a **local agent harness** that gives small Ollama models real tool execution on your PC.

```
~/.localpalace/localpalace.db   # all conversations, messages, wings, rooms, drawers
```

## Why LocalPalace

Small local models (Gemma3, CodeLLama, etc.) running on Ollama hit two walls:

1. **No tool support** — harnesses like OpenCode reject them for "no tools," and without real execution they hallucinate command outputs.
2. **4k token context cap** — tasks die mid-way when context runs out.

LocalPalace solves both:
- **Real tool execution** — `execute_command`, `read_file`, `write_file`, `list_directory` run on your OS; results are captured, never simulated.
- **Context compaction** — older history is summarized when approaching the 4k cap; tasks never stop for lack of context.
- **Retry/backoff** — failed tools retry with exponential backoff; the agent never stops before completion.
- **Memory palace** — every turn, tool call, and result is persisted to SQLite (wings → rooms → drawers) for scoped recall and learning.

## Install

```bash
pip install .
# or, editable for development:
pip install -e .
```

This installs the `localpalace` console script.

Or just double-click `LocalPalace.bat` to launch the GUI (Windows).

### Portable Ollama setup

For a fully portable install (no per-user `~/.ollama` writes), put Ollama in its own folder, e.g. `E:\Ollama`:

```bash
# start the portable server (listens on http://127.0.0.1:11434)
E:\Ollama\bin\ollama.exe serve

# pull small chat + embedding models
ollama pull qwen2.5-coder:1.5b
ollama pull gemma3:1b
ollama pull nomic-embed-text:latest
```

Models land in `E:\Ollama\models` and LocalPalace detects them there automatically (via the `OLLAMA_MODELS` / install metadata, not just `~/.ollama`).

## Requirements

- Python 3.10+
- [Ollama](https://ollama.com) running locally (`http://127.0.0.1:11434`) for LLM chat and the agent harness. Portable install works too (models then live in `E:\Ollama\models`).
- Works offline without Ollama too: `--no-llm` echoes input and still persists/searches it.

### Constrained laptops and optional AirLLM

For **4 GB total system RAM**, use a small quantized Ollama model (for example,
`gemma3:1b`) with a short context. LocalPalace already budgets model choice
against physical RAM. AirLLM does not compress weights: it streams model layers
from disk to reduce **GPU VRAM** use, which can help a laptop with a 4 GB GPU
and substantially more system RAM. It is not a safe way to run large models on
a 4 GB total-RAM laptop; PyTorch and Transformers have a substantial host-memory
cost, and disk streaming can make replies much slower.

AirLLM is an experimental, chat-only option. The agent/tool harness, memory
classification, and embeddings continue to use Ollama. Install its optional
dependencies only on a machine with adequate RAM, then set a Hugging Face model
ID or local model directory and restart LocalPalace:

```powershell
pip install ".[airllm]"
$env:LOCALPALACE_AIRLLM_MODEL = "Qwen/Qwen2.5-1.5B-Instruct"
```

When configured, the model appears as `airllm:<model-name>` in the chat model
list. Select it for plain Chat mode. AirLLM and Windows compatibility have not
been runtime-verified in this project; the base Ollama path remains the
supported option for 4 GB system-RAM laptops.

### Model response timeout

Generation no longer uses a fixed *total* deadline. The client asks Ollama for a
stream even on blocking calls, so the limit measures **silence between tokens**
(prompt evaluation and long thinking are fine as long as data keeps arriving).
Default **360 s** of silence; override without touching code:

```bash
set LOCALPALACE_OLLAMA_CHAT_TIMEOUT=900    # Windows
export LOCALPALACE_OLLAMA_CHAT_TIMEOUT=900  # POSIX
```

## CLI usage

```bash
# Hardware diagnostics + per-model KV-cache budget
python -m localpalace hw

# Start a new conversation
python -m localpalace new --title "project planning"

# One-shot chat (echo only, no Ollama)
python -m localpalace chat --no-llm --text "hello palace"

# One-shot chat with an Ollama model (picked automatically for your budget)
python -m localpalace chat --text "hello palace" --model qwen2.5-coder:1.5b

# Interactive chat
python -m localpalace chat -i --model qwen2.5-coder:1.5b --wing default

# Interactive chat, stream tokens
python -m localpalace chat -i -s

# Resume an existing conversation
python -m localpalace chat --conversation 3

# Mine a conversation into the palace
python -m localpalace mine 3 --wing chattest

# Search the palace (FTS keyword; semantic when an embedding model is available)
python -m localpalace search "planning" --wing chattest --room plans

# Show palace structure
python -m localpalace show

# Open the desktop GUI (Palace, Conversations, Search, Harness, Chat)
python -m localpalace gui

# Harness: list tools
python -m localpalace harness tools

# Harness: run the agent on an objective
python -m localpalace harness run "list files in the current directory" --model gemma3

# Harness: view a past task
python -m localpalace harness task 1

# Harness: list recent tasks
python -m localpalace harness list
```

## GUI

Double-click `LocalPalace.bat` or run `python -m localpalace gui`. Five tabs:

| Tab | Purpose |
|-----|---------|
| **Palace** | Wings → Rooms → messages tree. Double-click a message to open its conversation. |
| **Conversations** | Recent conversations; click to load full history. |
| **Search** | Keyword (FTS5) + semantic search, scoped to selected wing/room. |
| **Harness** | Enter an objective; the agent executes real tools and reports results. |
| **Chat** | Talk to Ollama; every turn persists and files into the palace. |

## Memory model (the palace)

| Term | Meaning |
|------|---------|
| **Wing** | A person or project (top-level namespace) |
| **Room** | A topic inside a wing |
| **Drawer** | One verbatim message filed inside a room |

`chat` auto-files every turn into `default/general`. `mine` backfiles an entire conversation into a wing, classifying each message into a room. Refiling is idempotent.

## Storage

All data lives in a single SQLite database at `~/.localpalace/localpalace.db`. Override with `LOCALPALACE_DB`:

```bash
LOCALPALACE_DB=/tmp/test.db python -m localpalace search "query"
```

Run performance analytics use a separate DuckDB columnar ledger at
`~/.localpalace/analytics.duckdb` (override with `LOCALPALACE_ANALYTICS_DB`).
SQLite remains the source of truth for conversations, memory, and live state.
The ledger stores run IDs, source/backend/model/task labels, timestamps, timing
and token counts, tool counts, and completion status. It never stores prompts,
responses, file paths, or tool arguments. DuckDB runs with one thread and a
128 MB memory limit for low-memory laptops. Loam batches summaries through the
authenticated LocalPalace API and keeps them in a local retry outbox while the
service is offline. Analytics endpoints are `GET /api/analytics/summary` and
`GET /api/analytics/runs`; both use the existing `/api` token authentication.

## Development

```bash
python -m compileall localpalace tests   # syntax check
python -m pytest tests -q                # run all tests (62)
pip install -e .                         # editable install
```

## License

MIT
