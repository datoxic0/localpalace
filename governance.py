"""Native LocalPalace Governance — Strict Truth, System-Aware LLM Tuner, and Job OS Governor.

These three pillars are built directly into LocalPalace's Agent, Harness,
and Chat runtime so every local model receives them from turn 1 without
external wrappers:

  1. Strict Truth & Code Quality (always active)
     - 0-temperature, strictly factual, zero hallucination
     - Never fabricate tool outputs, file paths, or command results
     - Verify edits by reading back; STOP & diagnose on 2nd identical failure
     - Innovation mandate: production-grade code, durable paths (never %TEMP%)

  2. System-Aware LLM Tuner (always active)
     - Reads real RAM, CPU cores, GPU/VRAM via `hardware.py`
     - Computes per-model KV-cache budget and snaps `num_ctx` to a safe
       power of 2 so local models neither OOM/thrash nor under-utilize RAM
     - Injects machine + context budget telemetry into the system prompt

  3. Job OS Governor (DART-aware, active for complex tasks)
     - Classifies task environment: Clear / Complicated / Complex / Chaotic
     - For Complicated/Complex/Chaotic tasks, enforces Job Description
       (Outcome, Tool Boundaries, Verification Protocol), iterative small
       experiments, and end-to-end verification before FINAL ANSWER
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Optional

from .hardware import (
    Machine,
    ModelInfo,
    compute_budget,
    detect_machine,
    detect_ollama,
    make_verdict,
)


# ──────────────────── 1. Strict Truth & Code Quality ──────────────────

STRICT_TRUTH_PROMPT = """\
[STRICT TRUTH & CODE QUALITY MANDATE — ALWAYS ACTIVE]
- 0-Temperature Factual Persona: drop pleasantries and blind agreeableness.
  State only verified facts from tool outputs, files read, or code observed.
- Zero Hallucination: NEVER guess or simulate file contents, command outputs,
  symbol names, or test results. If unknown, inspect with a tool first.
- Evidence Gate: never claim "Done", "Fixed", "Running", or "Verified" without
  observed tool output proving it after your final edit.
- Verify Edits: after modifying any file, read it back or run a check to confirm.
- Innovation Mandate: build reusable, production-grade solutions, never cheap
  hacks. On a 2nd identical failure, STOP retrying blind — inspect state and
  diagnose the root cause first.
- Durable Paths: never place essential files or configs in %TEMP%.
"""


# ──────────────────── 2. System-Aware LLM Tuner ───────────────────────

@dataclass
class TunedRuntime:
    model: Optional[str]
    num_ctx: int
    total_ram_gb: float
    free_ram_gb: float
    logical_cores: int
    gpu_name: str
    vram_gb: float
    inference_budget_gb: float
    model_size_gb: Optional[float]
    max_safe_ctx: Optional[int]
    fits_budget: bool
    reason: str

    def to_prompt_block(self) -> str:
        size_str = f"{self.model_size_gb:.2f} GB" if self.model_size_gb is not None else "unknown"
        safe_str = str(self.max_safe_ctx) if self.max_safe_ctx is not None else "unknown"
        return (
            "[SYSTEM-AWARE LLM TUNER — HARDWARE & CONTEXT BUDGET]\n"
            f"- Machine: {self.total_ram_gb:.2f} GB RAM ({self.free_ram_gb:.2f} GB free), "
            f"{self.logical_cores} cores, GPU: {self.gpu_name} ({self.vram_gb:.2f} GB VRAM)\n"
            f"- Inference Budget: {self.inference_budget_gb:.2f} GB | "
            f"Model: {self.model or 'auto'} ({size_str})\n"
            f"- Active num_ctx: {self.num_ctx} tokens (max safe for RAM: {safe_str}, "
            f"fits_budget={self.fits_budget})\n"
            "- Keep tool outputs and reasoning concise to respect the active context window."
        )


@lru_cache(maxsize=1)
def _cached_machine() -> Machine:
    return detect_machine()


def tune_for_model(
    model: Optional[str] = None,
    requested_ctx: Optional[int] = None,
) -> TunedRuntime:
    """Detect machine hardware and tune model + num_ctx to fit KV-cache budget."""
    machine = _cached_machine()
    ollama_state, models = detect_ollama()
    budget_rows, _reserve_gb, inference_budget_gb = compute_budget(machine, models)
    verdict = make_verdict(machine, ollama_state, budget_rows, _reserve_gb, inference_budget_gb)

    chosen_model = model or verdict.recommended_model or (models[0].name if models else None)
    row = next((b for b in budget_rows if b.name == chosen_model), None)

    max_safe = row.max_context if row else verdict.recommended_context
    fits = row.fits_budget if row else True
    model_size = row.size_gb if row else None

    if requested_ctx is not None and requested_ctx > 0:
        # Respect explicit request, but clamp if we measured a tighter hardware ceiling
        if max_safe is not None and requested_ctx > max_safe:
            num_ctx = max_safe
        else:
            num_ctx = requested_ctx
    else:
        num_ctx = max_safe or 4096

    return TunedRuntime(
        model=chosen_model,
        num_ctx=num_ctx,
        total_ram_gb=machine.total_ram_gb,
        free_ram_gb=machine.free_ram_gb,
        logical_cores=machine.logical_cores,
        gpu_name=machine.gpu_name,
        vram_gb=machine.vram_gb,
        inference_budget_gb=inference_budget_gb,
        model_size_gb=model_size,
        max_safe_ctx=max_safe,
        fits_budget=fits,
        reason=verdict.reason,
    )


# ──────────────────── 3. Job OS Governor (DART) ───────────────────────

_CHAOTIC_RE = re.compile(
    r"\b(broken|crash|down|urgent|outage|failing|won't start|cant start|502|500|exception|traceback)\b",
    re.IGNORECASE,
)
_COMPLEX_RE = re.compile(
    r"\b(architect|build|create|implement|migrate|refactor|audit|diagnose|debug|integrate|"
    r"design|optimize|rewrite|multi|pipeline|harness|system|full|end-to-end)\b",
    re.IGNORECASE,
)
_COMPLICATED_RE = re.compile(
    r"\b(analyze|compare|configure|tune|setup|install|verify|test|search|inspect|explain)\b",
    re.IGNORECASE,
)


def classify_dart(objective: str) -> tuple[str, str]:
    """Classify task environment into (DART_level, protocol)."""
    text = objective.strip()
    word_count = len(text.split())
    has_chain = any(sep in text.lower() for sep in (" and then ", " then ", " and also ", ";"))

    if _CHAOTIC_RE.search(text):
        return "Chaotic", "Act First (stabilize & inspect live state before changing files)"
    if _COMPLEX_RE.search(text) or (has_chain and word_count >= 10) or word_count >= 22:
        return "Complex", "Small Experiments (triage -> Job Description -> iterative tool steps -> verify)"
    if _COMPLICATED_RE.search(text) or has_chain:
        return "Complicated", "Specialist (inspect real files/state -> execute -> verify)"
    return "Clear", "Checklist (direct answer or single-step tool check)"


def discover_skill_names(limit: int = 20) -> list[str]:
    """Discover installed skill names from standard local skill roots (best-effort)."""
    roots = [
        Path(r"C:\Coding-and-Programming-env\global-skills"),
        Path.home() / ".gemini" / "config" / "skills",
    ]
    names: list[str] = []
    seen: set[str] = set()
    for root in roots:
        if not root.is_dir():
            continue
        try:
            for entry in sorted(root.iterdir()):
                if entry.is_dir() and (entry / "SKILL.md").exists():
                    if entry.name not in seen:
                        seen.add(entry.name)
                        names.append(entry.name)
                        if len(names) >= limit:
                            return names
        except OSError:
            continue
    return names


def build_governor_prompt(objective: str) -> tuple[str, str]:
    """Return (dart_level, governor_prompt_block) for the given objective."""
    dart, protocol = classify_dart(objective)

    if dart == "Clear":
        block = (
            "[JOB OS GOVERNOR — DART: Clear | Protocol: Checklist]\n"
            "- Simple/direct task: answer directly if no tool is needed, or run the\n"
            "  exact tool needed and report the verified result concisely."
        )
        return dart, block

    skills = discover_skill_names(limit=15)
    skills_line = f"- Installed skill catalog: {', '.join(skills)}\n" if skills else ""

    block = (
        f"[JOB OS GOVERNOR (PILLAR V) — DART: {dart} | Protocol: {protocol}]\n"
        "For this non-trivial task, operate under Job-Centric Governance:\n"
        "1. Triage & Job Description: identify the exact Outcome, Tool Boundaries,\n"
        "   and Verification Protocol before editing or concluding.\n"
        "2. Inspect Before Acting: enumerate files/state with tools first; never\n"
        "   operate blind or assume file contents.\n"
        "3. Small Experiments & Stop Conditions: execute step-by-step, observe real\n"
        "   tool output after each step, and STOP to report if blocked or out of bounds.\n"
        "4. End-to-End Verification: verify the final state via tools before giving\n"
        "   your final answer.\n"
        f"{skills_line}"
    ).rstrip()
    return dart, block
