# LocalPalace

Unified local AI tool: memory + inference for Ollama models. All offline, zero API required.

LocalPalace combines a **MemPalace-style memory system** (wings → rooms → drawers) with **hardware-aware Ollama inference** (KV-cache budgeting). Every conversation is persisted to SQLite with FTS5 keyword search and optional semantic (embedding) search, then filed into the palace for scoped recall.

```
~/.localpalace/localpalace.db   # all conversations, messages, wings, rooms, drawers
```

## Install

```bash
pip install .
# or, editable for development:
pip install -e .
```

This installs the `localpalace` console script.

## Requirements

- Python 3.10+
- [Ollama](https://ollama.com) running locally (`http://127.0.0.1:11434`) for LLM chat and embeddings.
- Works offline without Ollama too: `--no-llm` echoes input and still persists/searches it.

## CLI usage

```bash
# Hardware diagnostics + per-model KV-cache budget
python -m localpalace hw

# Start a new conversation
python -m localpalace new --title "project planning"

# One-shot chat (echo only, no Ollama)
python -m localpalace chat --no-llm --text "hello palace"

# One-shot chat with an Ollama model
python -m localpalace chat --text "hello palace" --model qwen2.5:7b

# Interactive chat
python -m localpalace chat -i --model qwen2.5:7b --wing default

# Interactive chat, stream tokens
python -m localpalace chat -i -s

# Resume an existing conversation
python -m localpalace chat --conversation 3

# Mine a conversation into the palace (files messages into wing/room drawers)
python -m localpalace mine 3 --wing chattest

# Search the palace (FTS keyword; semantic when an embedding model is available)
python -m localpalace search "planning" --wing chattest --room plans
python -m localpalace search "planning" --no-semantic

# Show palace structure (wings → rooms → message counts)
python -m localpalace show

# Open the desktop GUI (palace navigator, conversations, search, chat, hardware)
python -m localpalace gui
```

### GUI

The desktop GUI (`python -m localpalace gui`) opens a Tkinter window with four views:

- **Palace** — tree navigator of wings → rooms → messages. Double-click a message to open its conversation.
- **Conversations** — recent conversations; click one to load its full message history.
- **Search results** — keyword (FTS5) + semantic search across the palace, scoped to the selected wing/room.
- **Chat** — send messages to Ollama; every turn is persisted and auto-filed into the palace.

The bottom chat bar works with or without Ollama (`--no-llm` echo mode still persists). Hardware diagnostics are available from the File menu.

## Memory model (the palace)

| Term | Meaning |
|------|---------|
| **Wing** | A person or project (top-level namespace) |
| **Room** | A topic within a wing |
| **Drawer** | One verbatim message filed inside a room |

`chat` automatically files every user + assistant turn into `default`/`general` (or `--wing`/auto-classified room). `mine` backfiles an entire conversation, classifying each message into a room (heuristic by default; LLM classification when an Ollama model is configured). Refiling is idempotent — re-mining reports already-filed messages as duplicates instead of duplicating drawers.

## Storage

All data lives in a single SQLite database at `~/.localpalace/localpalace.db`. Override with the `LOCALPALACE_DB` environment variable:

```bash
LOCALPALACE_DB=/tmp/test.db python -m localpalace search "query"
```

## Development

```bash
python -m compileall localpalace        # syntax check
python -m pytest                        # run tests (tests/ requires pytest)
pip install -e .                        # editable install
```
