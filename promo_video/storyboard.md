# LocalPalace explainer + pitch + promo

**Length:** 105 seconds  
**Master:** 1920×1080, 30 fps  
**Draft:** 960×540, 30 fps  
**Look:** dark, calm software keynote; warm ivory type, cyan/green memory accents, vector UI and subtle parallax.  
**Audio:** locally generated music bed and UI cues with scene-timed offline Windows SAPI voiceover. All assets and tools free/local.

## Scene 1 · Hook — 0:00–0:10 (10 s)

**On screen:** Fragments of a useful answer drift away into disconnected chat windows. Headline resolves: “Your AI forgets the work.” Then LocalPalace appears as the place where a conversation can be kept and found.
**Voice/copy:** “Good work gets buried in the chat. LocalPalace gives local AI a place to keep it.”
**Motion/camera:** Each fragment slides away; a central memory drawer catches and files the useful line. Slow camera push toward the drawer.
**Claim source:** README lines 3–5, 18–22. The headline is a broad problem framing, not a guarantee about every AI product.

## Scene 2 · Problem — 0:10–0:24 (14 s)

**On screen:** Two pressures around small local models: “Tools?” and “Context?” The labels resolve into the README’s documented challenges: tool support and a 4k-token context cap. Avoid implying every model or harness has these limits.
**Voice/copy:** “Small local models can hit tool and context limits. LocalPalace brings memory, inference and a tool harness into one local workflow.”
**Motion/camera:** The two labels crowd the frame, then slot into a single, organized workspace.
**Claim source:** README lines 13–22; compactor.py lines 1–15.

## Scene 3 · What it is — 0:24–0:40 (16 s)

**On screen:** A vector schematic maps the documented interface areas (Chat, Palace, Search, Harness) around one workspace. A concise diagram maps Wing → Room → Drawer.
**Voice/copy:** “Chat with Ollama. File messages into wings, rooms and drawers. Keep the conversation history in a local SQLite database.”
**Motion/camera:** The schematic pans slowly; the Palace tree expands one level at a time with staggered entries.
**Claim source:** README lines 5, 91–111, 113–119; store.py lines 35–79.

## Scene 4 · Real demo — 0:40–1:10 (30 s)

**On screen:** Show terminal output from a real local run: a `--no-llm` echo turn, followed by a keyword search returning the stored user and assistant messages. Label the echo mode clearly; do not present it as an Ollama-generated answer. Use a temporary database so the demo does not alter existing user data.
**Voice/copy:** “Even without Ollama, no-LLM mode can echo a message and keep it retrievable. Search the palace by keyword. With Ollama and an embedding model available, semantic search can also contribute results.”
**Motion/camera:** Command and output lines reveal in sequence; the search result gets a soft highlight. Gentle camera push across the exact result.
**Claim source:** README lines 38–40, 51–53, 69–76; chat.py lines 177–195; memory.py lines 191–233.

## Scene 5 · Why it’s different — 1:10–1:32 (22 s)

**On screen:** Three evidence-backed qualities, each paired with a real UI/code-shaped visual: “Local-first storage” (SQLite), “Real tool calls” (four tools), “Context-aware” (older history can be summarized while recent messages are retained). Present as an integrated combination, not a superiority claim.
**Voice/copy:** “Local-first storage. Real tool execution. Context compaction that summarizes older history while keeping recent messages in the working window.”
**Motion/camera:** Three cards enter six frames apart; the camera eases back to show them connected around LocalPalace.
**Claim source:** store.py lines 35–79; README lines 18–22; tools.py lines 307–338 and 369–490; compactor.py lines 25–56.

## Scene 6 · Call to action — 1:32–1:45 (13 s)

**On screen:** LocalPalace title with “Run locally · Try no-LLM mode,” the documented example command, and “Start with the README.” End on “Try LocalPalace.”
**Voice/copy:** “Try LocalPalace’s no-LLM echo workflow, then explore its memory and local tools.”
**Motion/camera:** UI recedes into the memory-drawer mark; title lands, then CTA holds with subtle drift.
**Claim source:** README lines 40, 42–53, 78–88; `__main__.py` lines 144–224.

---

**Timing check:** 10 + 14 + 16 + 30 + 22 + 13 = **105 seconds**.  
**Aspirational language excluded:** no claim that tasks always complete, that retries always succeed, or that the product is better than competing tools.  
**Build constraint:** all motion deterministic and offline; the terminal demo text must match the saved output of the actual command run. Interface schematics are illustrative vectors, not screenshots.

