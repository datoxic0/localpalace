"""LocalPalace - Unified local AI tool for Ollama models

Combines MemPalace's memory system with Colibri's hardware-aware inference.
All offline, zero-API required.
"""
__version__ = "0.1.0"

# Re-export core modules for easy access
from .hardware import detect_machine, diagnose
from .ollama_client import OllamaClient
from .store import open_store, Store
from .memory import Memory, _guess_room, MineResult
from .chat import Chat, ChatTurn

# Convenience entry point
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "__main__":
        import __main__
        __main__.main()