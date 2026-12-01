# LocalPalace User Guide

LocalPalace is your local AI memory palace: conversations, memory filing, search, and Ollama chat — all offline, zero API required.

Everything lives in one SQLite database: `~/.localpalace/localpalace.db` (override with `LOCALPALACE_DB`).

---

## 1. Quick start

### GUI (recommended)

Double-click:

```
E:\Coding-and-Programming\LocalPalace.bat
```

Or from a terminal:

```bash
cd E:\Coding-and-Programming
python -m localpalace gui
```

The GUI opens four tabs: **Palace**, **Conversations**, **Search**, and **Chat** (see section 3).

### CLI

From `E:\Coding-and-Programming`:

```bash
python -m localpalace <command> [options]
```

Available commands: `hw`, `search`, `new`, `mine`, `show`, `chat`, `gui`, `harness`.

---

## 2. The GUI in detail

Double-click `LocalPalace.bat` (or run `python -m localpalace gui`).

### Palace tab
Tree view: **Wings → Rooms → Messages**.
- A wing = a person or project (top-level).
- A room = a topic inside a wing.
- A message = one saved chat turn filed in a room.
- **Double-click** any message to open the conversation it belongs to.
- Buttons at the bottom create new wings/rooms.

### Conversations tab
Lists your recent conversations with title, last-updated time, and message count. Click one to load its full message history in the main pane.

### Search tab
Search the palace by keyword (FTS5) or semantic similarity (when an Ollama embedding model is available).
- Type a query and press **Search** or Enter.
- Results show a preview, where each message is filed (wing/room), and a score.
- Click a result to read the full message.
- If you have a wing/room selected in the Palace tab, search is scoped to that wing/room automatically.

### Harness tab — agent with real tool execution
Enter an objective and click **Run Agent**. LocalPalace starts a local agent that:
- Thinks about what tool to call
- Executes a **real** tool on your PC (command, file read/write, directory listing) — output is captured from the OS, never simulated
- Observes the result, then decides the next action
- Retries failed tools with backoff, compacts context when approaching Ollama's 4k token cap, and never stops before the task completes

Tools available: `execute_command`, `read_file`, `write_file`, `list_directory`.
Destructive commands (`del`, `rm`, `format`, `shutdown`, etc.) are denied. File access is restricted to your home directory and the current working directory.

### Chat tab
Type at the bottom and hit **Send** or Enter.
- If Ollama is running with a model pulled, it chats with that model.
- Without Ollama it echoes your input (still saved and filed — useful offline).
- Every turn (yours + the reply) is persisted and auto-filed into the palace under `default/general` (or the wing you set).

### File menu
- **New conversation** — start a fresh conversation.
- **Hardware diagnostics** — shows RAM, CPU, GPU/VRAM, Ollama state, and per-model KV-cache budget (which models fit your machine and at what context length).
- **Exit** — close the app.

---

## 3. Memory model (wings, rooms, drawers)

| Term | Meaning |
|------|---------|
| **Wing** | A person or project — top-level namespace |
| **Room** | A topic inside a wing |
| **Drawer** | One verbatim message filed in a room |

`chat` auto-files every turn into `default/general`. `mine` backfills an entire conversation into a wing of your choice, classifying each message into a room (heuristic by default; LLM-classified when an Ollama model is configured). Refiling is idempotent — re-mining reports already-filed messages as duplicates instead of duplicating them.

---

## 4. CLI command reference

Run from `E:\Coding-and-Programming`:

```
python -m localpalace <command> ...
```

### `gui`
Open the desktop GUI (section 2).

### `chat` — talk to a model
```bash
# one-shot, echo only (no Ollama needed)
python -m localpalace chat --no-llm --text "hello palace"

# one-shot with an Ollama model
python -m localpalace chat --text "hello palace" --model qwen2.5-coder:1.5b

# interactive chat
python -m localpalace chat -i --model qwen2.5-coder:1.5b --wing default

# stream tokens as they arrive
python -m localpalace chat -i -s

# resume an existing conversation
python -m localpalace chat --conversation 3
```

### `new` — start a conversation
```bash
python -m localpalace new --title "project planning"
```

### `mine` — file a conversation into the palace
```bash
# pick a conversation interactively, file into 'default' wing
python -m localpalace mine

# file a specific conversation id into a wing
python -m localpalace mine 3 --wing chattest
```

### `search` — search the palace
```bash
# keyword search (FTS5)
python -m localpalace search "planning"

# scoped to a wing/room
python -m localpalace search "planning" --wing chattest --room plans

# keyword only, no semantic embeddings
python -m localpalace search "planning" --no-semantic

# fewer/more results
python -m localpalace search "planning" --limit 25
```

### `show` — view palace structure
```bash
python -m localpalace show
```

### `hw` — hardware + Ollama budget
```bash
python -m localpalace hw
```
Prints RAM, CPU, GPU/VRAM, Ollama installation/running state, and per-model max context that fits your inference budget.

**Budget-aware model picking:** LocalPalace computes your usable inference budget as total RAM minus an OS reserve (2.5 GB on this machine, or 20% of RAM whichever is larger). `chat` and `harness` then pick the **largest chat-capable model that fits** the budget — on this machine that is `qwen2.5-coder:1.5b` (0.92 GB) for chat and `gemma3:1b` (0.75 GB) as a lighter option. Embedding search uses `nomic-embed-text:latest` (0.26 GB). Larger models are skipped automatically unless you pass `--model` explicitly and they fit.

### `harness` — local agent harness with real tool execution
The harness addresses the core limitation of small Ollama models (Gemma3, CodeLLama, etc.): they have no native tool support in harnesses like OpenCode, so they hallucinate command outputs and tasks die mid-way. LocalPalace gives them **real tool execution**, **context compaction** (never hit the 4k token wall), and **retry/backoff** (never stop before completion).

```bash
# List available tools + safety policy
python -m localpalace harness tools

# Run the agent to completion on an objective
python -m localpalace harness run "list files in the current directory" --model gemma3

# Specify a model and context size
python -m localpalace harness run "read the README and summarize it" --model qwen2.5-coder:1.5b --num-ctx 8192

# View a past task's conversation history
python -m localpalace harness task 1

# List recent tasks
python -m localpalace harness list --limit 20
```

Safety policy: destructive commands are denied by default; file access is restricted to your home directory and the current working directory. Every tool result is real OS output — never simulated.

---

## 5. Example workflow

1. **Start a chat**
   ```bash
   python -m localpalace chat -i --model qwen2.5-coder:1.5b --wing project-alpha
   ```
   Talk for a while. Every turn is saved and filed into `project-alpha`.

2. **Mine an old conversation**
   ```bash
   python -m localpalace mine 7 --wing project-alpha
   ```
   Files all messages of conversation 7 into `project-alpha`, sorting them into rooms automatically.

3. **Search later**
   ```bash
   python -m localpalace search "database schema" --wing project-alpha
   ```
   Or open the GUI, use the **Search** tab, and click results to read them.

4. **Check your machine can run a model**
   ```bash
   python -m localpalace hw
   ```

---

## 6. Storage & configuration

- Default database: `~/.localpalace/localpalace.db`
- Override: set `LOCALPALACE_DB` before running
  ```bash
  set LOCALPALACE_DB=C:\some\path\custom.db
  python -m localpalace search "query"
  ```
- Ollama is expected at `http://127.0.0.1:11434`. Install it from https://ollama.com and pull models with `ollama pull <model>`. Portable installs are supported — start them with `E:\Ollama\bin\ollama.exe serve`, and models live in `E:\Ollama\models` (LocalPalace finds them there).

---

## 7. Troubleshooting

| Problem | Cause / Fix |
|---------|-------------|
| `No module named localpalace` | You ran from inside the `localpalace\` folder. Run from `E:\Coding-and-Programming` instead, or double-click `LocalPalace.bat`. |
| GUI doesn't open / no window | Confirm `python -m localpalace gui` runs without error from `E:\Coding-and-Programming`. Tkinter is bundled with Python on this machine. |
| "No Ollama models found" | Ollama isn't running or has no models. Start Ollama and run `ollama pull <model>`, or use `--no-llm` for echo mode. |
| "Model 'x' not found in Ollama" | The model isn't pulled. Run `ollama pull x` or pick a model from `hw` output. |
| Search returns nothing | The palace is empty, or the query matches nothing. Mine a conversation first (`mine`), then search. |
| Double-click `LocalPalace.bat` does nothing | Ensure `python` is on your PATH. The `.bat` sets the working directory to `E:\Coding-and-Programming` automatically. |
| Ollama takes a long time to start | Cold start takes up to 20 s. Launch `E:\Ollama\bin\ollama.exe serve` and wait for it to respond on `http://127.0.0.1:11434` before running `hw` or `chat`. |
| Model metadata / arch not detected | Portable Ollama metadata path is resolved automatically (`FROM` path → `OLLAMA_MODELS` → home). Large models (> inference budget) are skipped by the budget-aware picker. |
| Chat or harness feels slow | Large models exceed your 1.4 GB inference budget and won't run. LocalPalace picks small ones automatically (`qwen2.5-coder:1.5b`, `gemma3:1b`); use `--model` to override if you know it fits. |
| `LLM_KV_CACHE_OOM` / slow generations | Large-context big models won't fit in RAM; the KV-cache budget prunes them. Expect ~10–15× faster chat with the small models. |

---

## 8. Files

```
E:\Coding-and-Programming\
├── LocalPalace.bat              # double-click GUI launcher
├── localpalace/
│   ├── __main__.py              # CLI entry point
│   ├── chat.py                  # chat orchestration + palace filing
│   ├── store.py                 # SQLite storage + FTS + semantic search
│   ├── memory.py                # wings/rooms/drawers + filing + search
│   ├── ollama_client.py         # Ollama HTTP client (stdlib only)
│   ├── hardware.py              # hardware detection + KV-cache budget
│   ├── gui.py                   # Tkinter desktop GUI
│   ├── tools.py                 # safe real tool execution (commands, files)
│   ├── compactor.py             # context compaction for 4k token cap
│   ├── agent.py                 # think-act-observe agent with retry/backoff
│   ├── harness.py               # harness engine + CLI subcommands
│   └── __init__.py
├── README.md                    # GitHub README (project root)
├── localpalace/
│   ├── LOCALPALACE_GUIDE.md     # this user guide
│   └── __init__.py
└── tests/
    ├── test_localpalace.py      # 35 tests (store, memory, chat, hardware)
    └── test_harness.py          # 27 tests (tools, compactor, agent, harness)
```

---

**Need help?** Run `python -m localpalace --help` for the CLI, or open the GUI and use the File → Hardware diagnostics panel to check your machine.
