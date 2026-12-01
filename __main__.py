"""LocalPalace CLI - unified local AI memory + inference for Ollama models.

Usage:
    python -m localpalace chat                     # interactive chat
    python -m localpalace chat --text 'hello'      # one-shot chat
    python -m localpalace search <query>           # search palace
    python -m localpalace mine <conv_id>           # mine a conversation into palace
    python -m localpalace new                       # start new conversation
    python -m localpalace show                      # show palace structure
    python -m localpalace hw                        # hardware diagnostics

All data stored in ~/.localpalace/localpalace.db.
"""
import argparse
import sys

import uvicorn

from .hardware import detect_machine, diagnose
from .ollama_client import OllamaClient, pick_chat_model
from .store import open_store, Store
from .memory import Memory
from .chat import Chat, ChatTurn
from .gui import main as gui_main
from .harness import harness_main
from .web_server import app as web_app


def _open(args) -> tuple[Store, OllamaClient]:
    """Open store + ollama client."""
    store = open_store()
    ollama = OllamaClient()
    return store, ollama


def cmd_hw(_args):
    """Hardware diagnostics + Ollama model budget."""
    m = detect_machine()
    result = diagnose(machine=m)
    import json
    print(json.dumps(result, indent=2))


def cmd_search(args):
    """Search the palace."""
    store, ollama = _open(args)
    try:
        q = args.query
        wing = args.wing
        room = args.room
        limit = args.limit if args.limit else 10
        semantic = not args.no_semantic

        memory = Memory(store, ollama)
        results = memory.search_palace(q, wing=wing, room=room,
                                       limit=limit, semantic=semantic)
        if not results:
            print("No results found.")
            return
        for i, (m, score) in enumerate(results, 1):
            tag = f"sim={score:.2f}" if score else "fts"
            print(f"{i}. [{m.role}] [{tag}] {m.content[:120]}...")
    finally:
        store.close()


def cmd_new(args):
    """Start a new conversation."""
    store, ollama = _open(args)
    try:
        conv = store.create_conversation(args.title or "")
        print(f"New conversation: id={conv.id} title='{conv.title}'")
        try:
            tags = ollama.tags()
            print(f"Ollama available: {len(tags)} models loaded")
            for t in tags:
                print(f"  - {t.name} ({t.size_gb} GB)")
        except Exception:
            print("Ollama not reachable (is it running?)")
    finally:
        store.close()


def cmd_show(args):
    """Show palace structure."""
    store, _ = _open(args)
    try:
        memory = Memory(store)
        palace = memory.list_palace()
        if not palace or all(not r for _, r in palace):
            print("Palace is empty.")
            return
        for wing, rooms in palace:
            print(f"\n=== Wing: {wing.name} ===")
            if not rooms:
                print("  (no rooms)")
                continue
            for room in rooms:
                msgs = store.list_drawer_messages(room.id, limit=3)
                print(f"  Room '{room.name}' ({len(msgs)} msgs)")
                for m in msgs[:1]:
                    print(f"    - {m.content[:80]}")
    finally:
        store.close()


def cmd_mine(args):
    """Mine a conversation into the palace."""
    store, ollama = _open(args)
    try:
        conv_id = None
        if args.conv_id:
            try:
                conv_id = int(args.conv_id)
            except ValueError:
                print("conv_id must be a number")
                return

        if conv_id is None:
            convs = store.list_conversations(limit=20)
            if not convs:
                print("No conversations found.")
                return
            print("Conversations:")
            for i, c in enumerate(convs, 1):
                print(f"  {i}. id={c.id} title='{c.title}'")
            sel = input("Select conversation number: ")
            try:
                idx = int(sel) - 1
                conv_id = convs[idx].id
            except (ValueError, IndexError):
                print("Invalid selection.")
                return

        memory = Memory(store, ollama)
        result = memory.file_conversation(conv_id, args.wing)
        print(f"Mined {result.filed} messages into '{args.wing}' wing "
              f"({result.duplicates} already filed, {result.skipped} empty) "
              f"({len(result.wings)} wing(s), {len(result.rooms)} room(s))")
    finally:
        store.close()


def cmd_chat(args):
    """Interactive or one-shot chat."""
    store, ollama = _open(args)
    try:
        chat = Chat(store, ollama, default_wing=args.wing or "default")

        # Resolve model
        model = args.model
        if not model and not args.no_llm:
            tags = ollama.tags()
            # Skip embedding-only models; user can override with --model
            default = pick_chat_model(tags)
            if default is None:
                print("No Ollama models found. Run: ollama pull <model>")
                return
            model = default.name

        if model:
            tags = ollama.tags()
            model_names = {t.name for t in tags}
            if model not in model_names:
                print(f"Model '{model}' not found in Ollama. Available models:")
                for t in tags:
                    print(f"  - {t.name}")
                print("Run: ollama pull <model-name>")
                return

        # Get or start conversation
        conv_id = args.conversation
        if conv_id is None and args.text:
            # one-shot: start a fresh conversation without prompting
            convo = chat.new_conversation("")
            print(f"New conversation: id={convo.id}")
        else:
            convo = chat.get_or_create_conversation(conv_id)
            if convo.id < 0:
                return

        if args.interactive:
            print(f"\n=== Chat ===")
            print(f"Model: {model or 'mimo-v2.6:latest'}")
            print(f"Wing: {args.wing or 'default'}")
            print(f"Conversation id={convo.id}")
            print("Type your messages, Ctrl-D to exit.\n")

            while True:
                try:
                    user_input = input("You: ")
                except (EOFError, KeyboardInterrupt):
                    print("\nGoodbye!")
                    break

                if not user_input.strip():
                    continue

                turn: ChatTurn | None = None
                if args.no_llm:
                    turn = chat.echo(convo.id, user_input, wing=args.wing)
                else:
                    turn = chat.send(convo.id, user_input, model=model,
                                     stream=args.stream, wing=args.wing)

                print(f"\nAssistant: {turn.assistant}\n")

        else:
            user_text = args.text
            if not user_text:
                print("Usage: python -m localpalace chat --text 'hello' [--model name] [--interactive]")
                return

            if args.no_llm:
                turn = chat.echo(convo.id, user_text, wing=args.wing)
            else:
                turn = chat.send(convo.id, user_text, model=model,
                                 wing=args.wing)

            print(f"User: {user_text}")
            print(f"Assistant: {turn.assistant}")

    finally:
        store.close()


def main():
    parser = argparse.ArgumentParser(
        prog="localpalace",
        description="Unified local AI tool: memory + inference for Ollama models",
    )

    sub = parser.add_subparsers(dest="command")

    sub.add_parser("hw", help="Hardware diagnostics + Ollama budget")

    p_search = sub.add_parser("search", help="Search the palace")
    p_search.add_argument("query", help="Search query")
    p_search.add_argument("--wing", default=None)
    p_search.add_argument("--room", default=None)
    p_search.add_argument("--limit", type=int, default=10)
    p_search.add_argument("--no-semantic", action="store_true")

    p_new = sub.add_parser("new", help="Start new conversation")
    p_new.add_argument("--title", default="")

    p_mine = sub.add_parser("mine", help="Mine conversation into palace")
    p_mine.add_argument("conv_id", nargs="?", help="Conversation ID")
    p_mine.add_argument("--wing", default="default")

    sub.add_parser("show", help="Show palace structure")

    p_chat = sub.add_parser("chat", help="Chat via Ollama with memory")
    p_chat.add_argument("--model", default=None, help="Ollama model name")
    p_chat.add_argument("--text", default=None, help="One-shot message")
    p_chat.add_argument("--interactive", "-i", action="store_true",
                        help="Interactive chat mode")
    p_chat.add_argument("--wing", default="default", help="Default wing name")
    p_chat.add_argument("--conversation", "-c", type=int, default=None,
                        help="Conversation ID")
    p_chat.add_argument("--stream", "-s", action="store_true",
                        help="Stream response tokens")
    p_chat.add_argument("--no-llm", action="store_true",
                        help="Skip Ollama, echo back")

    sub.add_parser("gui", help="Open the LocalPalace desktop GUI (Tkinter)")

    p_web = sub.add_parser("web", help="Open the LocalPalace web GUI (modern browser UI)")
    p_web.add_argument("--host", default="127.0.0.1", help="Bind host (default 127.0.0.1)")
    p_web.add_argument("--port", type=int, default=8000, help="Bind port (default 8000)")
    p_web.add_argument("--no-open", action="store_true",
                       help="Do not open the default browser")

    p_harness = sub.add_parser("harness", help="Run the local agent harness")
    p_harness.add_argument("harness_cmd", nargs="?", default=None,
                           help="harness subcommand: run / tools / task / list")
    p_harness.add_argument("rest", nargs=argparse.REMAINDER,
                           help="arguments passed to the harness subcommand")

    args = parser.parse_args()
    if not args.command:
        parser.print_help()
        return

    try:
        if args.command == "hw":
            cmd_hw(args)
        elif args.command == "search":
            cmd_search(args)
        elif args.command == "new":
            cmd_new(args)
        elif args.command == "mine":
            cmd_mine(args)
        elif args.command == "show":
            cmd_show(args)
        elif args.command == "chat":
            cmd_chat(args)
        elif args.command == "gui":
            gui_main()
        elif args.command == "web":
            import webbrowser
            url = f"http://{args.host}:{args.port}/"
            if not args.no_open:
                webbrowser.open(url)
            print(f"LocalPalace web GUI at {url}")
            uvicorn.run(web_app, host=args.host, port=args.port, log_level="info")
        elif args.command == "harness":
            if args.harness_cmd == "run":
                # First rest element is the objective (may contain spaces);
                # remaining elements are --model / --num-ctx flags.
                objective = args.rest[0] if args.rest else ""
                remaining = args.rest[1:]
                sys.exit(harness_main(["run", objective] + remaining))
            else:
                sys.exit(harness_main(args.rest))
    except Exception as e:
        import traceback
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()