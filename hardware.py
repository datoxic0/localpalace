"""Hardware detection + KV-cache budgeting for Ollama models.

Ported from system-aware-llm-tuner/detect.ps1 with verified measurements.
All reads are non-mutating: RAM, CPU cores, GPU/VRAM, Ollama model inventory,
per-model architecture metadata, and per-model max context that fits the
machine's inference budget.

Nothing here modifies system state.
"""

from __future__ import annotations

import json
import math
import os
import socket
import subprocess
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from typing import Optional

GB = 1024 * 1024 * 1024


_OLLAMA_BIN_CACHE: Optional[str] = None


def _resolve_ollama_bin() -> str:
    """Locate the ollama binary without any hardcoded drive letter.

    Resolution order (dynamic-drive-resolver skill: identify by WHAT it is,
    never by WHERE it is mounted):
      1. PATH (`ollama`) — covers installs that registered themselves
      2. the portable-drive marker `.drive_identity` == global-skills-portable,
         then <drive>\\Ollama\\bin\\ollama.exe — survives D:/E:/I:/J: changes
      3. standard installed locations (sibling laptop / desktop installs)
    Returns "ollama" as a last resort so callers still fail gracefully.
    """
    global _OLLAMA_BIN_CACHE
    if _OLLAMA_BIN_CACHE:
        return _OLLAMA_BIN_CACHE

    import string
    import shutil

    cand: list[str] = []
    which = shutil.which("ollama")
    if which:
        cand.append(which)

    try:
        for letter in string.ascii_uppercase:
            drive = f"{letter}:\\"
            marker = os.path.join(drive, ".drive_identity")
            try:
                if not os.path.isfile(marker):
                    continue
                # utf-8-sig strips a leading BOM (this marker file has one);
                # plain strip() leaves \ufeff and the compare always fails.
                with open(marker, "r", encoding="utf-8-sig", errors="replace") as f:
                    if f.read().strip() != "global-skills-portable":
                        continue
            except OSError:
                continue
            portable = os.path.join(drive, "Ollama", "bin", "ollama.exe")
            if os.path.isfile(portable):
                cand.append(portable)
    except Exception:
        pass

    local = os.environ.get("LOCALAPPDATA", "")
    if local:
        cand.append(os.path.join(local, "Programs", "Ollama", "ollama.exe"))

    for c in cand:
        if c and os.path.isfile(c):
            _OLLAMA_BIN_CACHE = c
            return c
    _OLLAMA_BIN_CACHE = "ollama"
    return "ollama"


def _run_ollama(args: list[str], timeout: int = 20) -> Optional[subprocess.CompletedProcess]:
    """Run an `ollama` CLI subcommand and decode its output as UTF-8.

    `text=True` alone decodes with the locale codec (cp1252 on this machine),
    which raises UnicodeDecodeError in the reader thread and leaves
    `result.stdout` as None — that crash propagates out of every caller.
    Always pin encoding="utf-8" with errors="replace".

    Returns a CompletedProcess, or None when the binary is missing, the
    command times out (cold start on a memory-pressured box can take
    several seconds), or the process fails to launch.
    """
    try:
        return subprocess.run(
            [_resolve_ollama_bin(), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        return None


# ──────────────────────────── machine ──────────────────────────────

@dataclass
class Machine:
    total_ram_gb: float
    free_ram_gb: float
    logical_cores: int
    gpu_name: str
    vram_gb: float


def detect_machine() -> Machine:
    """Read physical RAM, CPU cores, GPU/VRAM. Non-mutating."""
    import platform
    import ctypes

    # RAM via GlobalMemoryStatusEx (Windows) — more reliable than ctypes
    # on all Windows versions. Fall back to psutil-style if available.
    total_ram_gb = 0.0
    free_ram_gb = 0.0
    try:
        import ctypes
        from ctypes import wintypes

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", wintypes.DWORD),
                ("dwMemoryLoad", wintypes.DWORD),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullExtendedVirtual", ctypes.c_ulonglong),
            ]

        stat = MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))
        total_ram_gb = round(stat.ullTotalPhys / GB, 2)
        free_ram_gb = round(stat.ullAvailPhys / GB, 2)
    except Exception:
        pass

    logical_cores = os.cpu_count() or 0

    # GPU/VRAM via registry. Win32_VideoController.AdapterRAM overflows past
    # 4 GB, so read the memory values directly. Two Windows quirks made this
    # always report "unknown" before:
    #   1. adapters are NOT at \0000 (this machine's Intel HD 610 is at \0001)
    #   2. the value is named `DriverDesc`, not `DriverDescription`
    # VRAM for many adapters only exists under Control\Video\<guid>\0000.
    gpu_name = "unknown"
    vram_gb = 0.0
    try:
        import winreg

        HKLM = winreg.HKEY_LOCAL_MACHINE

        def _read(key, name):
            try:
                val, _ = winreg.QueryValueEx(key, name)
                return val
            except OSError:
                return None

        def _mem_to_gb(mem) -> float:
            if isinstance(mem, (bytes, bytearray)):
                if len(mem) not in (4, 8):
                    return 0.0
                mem = int.from_bytes(mem, "little")
            if not isinstance(mem, int) or mem <= 0:
                return 0.0
            return round(mem / GB, 2)

        cls = (r"SYSTEM\CurrentControlSet\Control\Class"
               r"\{4d36e968-e325-11ce-bfc1-08002be10318}")
        for i in range(64):
            try:
                key = winreg.OpenKey(HKLM, f"{cls}\\{i:04d}")
            except OSError:
                continue
            try:
                desc = _read(key, "DriverDesc") or _read(key, "DriverDescription")
                mem = _mem_to_gb(_read(key, "HardwareInformation.qwMemorySize")
                                 or _read(key, "HardwareInformation.MemorySize"))
                desc = str(desc).strip() if desc else ""
                if desc and (gpu_name == "unknown" or mem > vram_gb):
                    gpu_name = desc
                    vram_gb = max(vram_gb, mem)
            finally:
                winreg.CloseKey(key)

        if vram_gb == 0.0:
            video = r"SYSTEM\CurrentControlSet\Control\Video"
            try:
                vb = winreg.OpenKey(HKLM, video)
            except OSError:
                vb = None
            if vb is not None:
                try:
                    for j in range(64):
                        try:
                            vid = winreg.EnumKey(vb, j)
                        except OSError:
                            break
                        try:
                            vk = winreg.OpenKey(HKLM, f"{video}\\{vid}\\0000")
                        except OSError:
                            continue
                        try:
                            mem = _mem_to_gb(_read(vk, "HardwareInformation.qwMemorySize")
                                             or _read(vk, "HardwareInformation.MemorySize"))
                            if mem > vram_gb:
                                vram_gb = mem
                        finally:
                            winreg.CloseKey(vk)
                finally:
                    winreg.CloseKey(vb)
    except Exception:
        pass

    return Machine(
        total_ram_gb=total_ram_gb,
        free_ram_gb=free_ram_gb,
        logical_cores=logical_cores,
        gpu_name=gpu_name,
        vram_gb=vram_gb,
    )


# ──────────────────────────── ollama ───────────────────────────────

@dataclass
class OllamaState:
    installed: bool = False
    running: bool = False
    version: Optional[str] = None
    context_length: Optional[int] = None
    app_present: bool = False


@dataclass
class ModelInfo:
    name: str
    size_gb: float


def detect_ollama() -> tuple[OllamaState, list[ModelInfo]]:
    """Probe Ollama installation, running state, and model list via HTTP API.

    Returns (state, models). Non-mutating.

    Deliberately does NOT bail out when the `ollama --version` probe fails:
    on this portable install the cold start can exceed a short timeout (measured
    3.9 s with the system under memory pressure), and the HTTP probe below is
    the authoritative "is the server up" signal anyway. An early return here
    used to hide every pulled model and make the verdict report "not viable"
    while Ollama was actually serving fine.
    """
    state = OllamaState()
    models: list[ModelInfo] = []

    # 1. Binary presence / version (generous timeout, never fatal)
    result = _run_ollama(["--version"], timeout=20)
    if result is not None and result.returncode == 0:
        state.installed = True
        out = (result.stdout or "").strip()
        if out.startswith("ollama version is "):
            state.version = out[len("ollama version is "):]

    # 2. App presence / running via process name (Windows, optional psutil)
    try:
        import psutil
        for p in psutil.process_iter(["name"]):
            name = (p.info.get("name") or "").lower()
            if name == "ollama app":
                state.app_present = True
            elif name == "ollama":
                state.running = True
    except ImportError:
        pass

    # 3. Model list via HTTP — also the authoritative running check, so a
    #    missing psutil never reports a live server as "running: false".
    try:
        with urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=8) as resp:
            data = json.loads(resp.read())
        state.running = True
        for m in data.get("models", []) or []:
            name = m.get("name", "")
            size_gb = round(m.get("size", 0) / GB, 2)
            models.append(ModelInfo(name=name, size_gb=size_gb))
    except Exception:
        pass

    # Context length of currently loaded model via /api/ps
    try:
        with urllib.request.urlopen("http://127.0.0.1:11434/api/ps", timeout=5) as resp:
            data = json.loads(resp.read())
        ps_models = data.get("models", []) or []
        if ps_models:
            state.context_length = int(ps_models[0].get("context_length", 0) or 0)
    except Exception:
        pass

    return state, models


# ──────────────────── ollama lifecycle (the ONE launcher) ───────────────────
# LocalPalace owns starting `ollama serve`: LocalPalace.bat does it before the
# web server, and ensure_ollama_server() does it from Python so ANY launch
# path (bat, `python -m localpalace web`, Msinga's AI toggle) shares the same
# drive resolution, OLLAMA_MODELS wiring and readiness wait. Nobody else
# should spawn the binary themselves.

_ensure_lock = threading.Lock()


def _ollama_http_ready(timeout: float = 1.5) -> bool:
    """Authoritative liveness: the daemon answers /api/version with 200."""
    try:
        with urllib.request.urlopen("http://127.0.0.1:11434/api/version", timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def _portable_ollama_models_dir(ollama_bin: str) -> Optional[str]:
    """LocalPalace.bat parity: a portable install must serve ITS OWN store.

    Without OLLAMA_MODELS the daemon points at %USERPROFILE%\\.ollama — on
    this machine that start never finished serving HTTP (measured: listener
    bound, /api/version hangs), while the env-wrapped start answers in 25 ms.
    """
    try:
        root = os.path.dirname(os.path.dirname(os.path.normpath(ollama_bin)))
        if os.path.basename(root).lower() == "ollama":
            models = os.path.join(root, "models")
            if os.path.isdir(models):
                return models
    except Exception:
        pass
    return None


def _port_listening(port: int = 11434, timeout: float = 1.0) -> bool:
    """Raw TCP liveness — true while `serve` is still WARMING UP.

    The listener binds well before /api/version answers (measured: listener up,
    HTTP cold-start total ~52 s on this machine). Distinguishing "nobody home"
    from "starting" is what keeps ensure() from spawning a duplicate serve.
    """
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def ensure_ollama_server(timeout_s: float = 90.0) -> dict:
    """Start `ollama serve` if it is not already answering; wait for readiness.

    Idempotent and thread-safe (web startup and POST /api/ollama/start share
    one spawn). Never a blind sleep — polls /api/version until it is truly up.

    If the port is already LISTENING (another ensure call spawned it seconds
    ago and it is still warming up), we do NOT spawn a duplicate — a second
    `serve` would just die on the bind conflict while confusing the caller.

    Returns {started, online, pid, bin, error}.
    """
    with _ensure_lock:
        bin_path = _resolve_ollama_bin()
        if _ollama_http_ready():
            return {"started": False, "online": True, "pid": None,
                    "bin": bin_path, "error": None}

        proc = None
        if _port_listening():
            # Already starting (boot thread's spawn, or an operator's own
            # `ollama serve`) — fall through to the readiness poll only.
            pass
        else:
            env = dict(os.environ)
            models_dir = _portable_ollama_models_dir(bin_path)
            if models_dir and not env.get("OLLAMA_MODELS"):
                env["OLLAMA_MODELS"] = models_dir

            try:
                kwargs: dict = {}
                if os.name == "nt":
                    # Detached with its own process group: the daemon outlives
                    # LocalPalace exactly like the bat's `Start-Process` does
                    # (a shared console would kill it when the launcher closes).
                    kwargs["creationflags"] = (
                        getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
                        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
                    )
                    kwargs["close_fds"] = True
                proc = subprocess.Popen(
                    [bin_path, "serve"],
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    **kwargs,
                )
            except OSError as exc:
                return {"started": False, "online": False, "pid": None,
                        "bin": bin_path, "error": f"failed to spawn {bin_path}: {exc}"}

        # Readiness loop: the portable exe takes ~52 s to answer on this
        # machine (listener binds much earlier). 90 s default with cold-boot
        # headroom; the caller may pass more.
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            if _ollama_http_ready():
                return {"started": proc is not None, "online": True,
                        "pid": proc.pid if proc is not None else None,
                        "bin": bin_path, "error": None}
            time.sleep(0.4)
        return {"started": proc is not None, "online": False,
                "pid": proc.pid if proc is not None else None,
                "bin": bin_path,
                "error": f"not answering within {timeout_s:.0f}s"}


# ──────────────── per-model architecture (KV budget) ───────────────

@dataclass
class ModelArchitecture:
    layers: int
    kv_heads: int
    key_length: int
    value_length: int
    kv_per_token_b: int  # bytes per token, fp16 conservative


def _ollama_show_modelfile(model_name: str) -> Optional[str]:
    """Run `ollama show --modelfile <name>` and return the modelfile text."""
    result = _run_ollama(["show", "--modelfile", model_name], timeout=20)
    if result is None or result.returncode != 0:
        return None
    text = (result.stdout or "").strip()
    return text or None


def get_model_architecture(model_name: str) -> Optional[ModelArchitecture]:
    """Read per-model KV architecture from Ollama metadata JSON.

    Matches architecture keys by suffix (block_count, attention.head_count_kv,
    attention.key_length, attention.value_length) because the prefix varies
    (qwen35., llama., qwen2., ...).
    """
    modelfile = _ollama_show_modelfile(model_name)
    if not modelfile:
        return None

    import re

    from_match = re.search(r"(?m)^FROM\s+(\S+)", modelfile)
    if not from_match:
        return None
    blob = os.path.basename(from_match.group(1).strip())
    hash_hex = blob.replace("sha256-", "").replace(".json", "")
    meta_file = f"sha256-{hash_hex}.json"

    # Metadata lives next to the model store, NOT always in ~/.ollama.
    # A portable install (OLLAMA_MODELS=E:\Ollama\models) keeps it at
    # <OLLAMA_MODELS>/metadata — resolve it from the FROM path first, then
    # OLLAMA_MODELS, then the default user location.
    candidates = []
    blob_dir = os.path.dirname(from_match.group(1).strip())
    if blob_dir and os.path.basename(blob_dir).lower() == "blobs":
        candidates.append(os.path.join(os.path.dirname(blob_dir), "metadata", meta_file))
    env_models = os.environ.get("OLLAMA_MODELS")
    if env_models:
        candidates.append(os.path.join(env_models, "metadata", meta_file))
    candidates.append(os.path.join(os.path.expanduser("~"), ".ollama", "models",
                                   "metadata", meta_file))

    meta_path = next((p for p in candidates if os.path.exists(p)), None)
    if not meta_path:
        return None

    try:
        with open(meta_path, "r", encoding="utf-8") as f:
            meta = json.load(f)
        kv = meta.get("kv", {})
        props = kv if isinstance(kv, dict) else {}

        def find(suffix: str) -> Optional[int]:
            for k, v in props.items():
                if k.endswith(suffix):
                    try:
                        return int(v)
                    except (TypeError, ValueError):
                        return None
            return None

        layers = find(".block_count")
        kv_heads = find(".attention.head_count_kv")
        key_len = find(".attention.key_length")
        val_prop = find(".attention.value_length")
        val_len = val_prop if val_prop is not None else key_len

        # Older metadata (codellama, qwen2.5-coder) has no explicit
        # `.attention.key_length`, and encoder models (nomic-bert) have no
        # `.attention.head_count_kv`. Both values are derivable from keys that
        # ARE present, and each derivation matches the known architecture:
        #   head_dim = embedding_length / head_count
        #     llama (4096/32=128), qwen2 (3584/28=128), nomic-bert (768/12=64)
        #   full-attention encoders use one KV head per attention head
        if kv_heads is None:
            kv_heads = find(".attention.head_count")
        if key_len is None:
            heads = find(".attention.head_count")
            emb = find(".embedding_length")
            if heads and emb and emb % heads == 0:
                key_len = emb // heads
                if val_len is None:
                    val_len = key_len

        if not (layers and kv_heads and key_len):
            return None
        if val_len is None:
            val_len = key_len

        kv_per_token_b = 2 * layers * kv_heads * (key_len + val_len)  # fp16
        return ModelArchitecture(
            layers=layers,
            kv_heads=kv_heads,
            key_length=key_len,
            value_length=val_len,
            kv_per_token_b=kv_per_token_b,
        )
    except (OSError, json.JSONDecodeError, KeyError):
        return None


# ──────────────── budget & verdict ─────────────────────────────────

@dataclass
class ModelBudget:
    name: str
    size_gb: float
    arch_found: bool
    kv_per_token_mb: Optional[float]
    max_context: Optional[int]
    fits_budget: bool


@dataclass
class Verdict:
    os_reserve_gb: float
    inference_budget_gb: float
    recommended_model: Optional[str]
    recommended_context: Optional[int]
    local_llm_viable: bool
    reason: str
    actions: list[str]


def compute_budget(machine: Machine, models: list[ModelInfo]) -> tuple[list[ModelBudget], float, float]:
    """Compute per-model max context that fits the inference budget.

    os_reserve = max(2.5 GB, 20% of total RAM)
    inference_budget = total_ram - os_reserve
    room = inference_budget - model_size
    max_ctx = floor(room / kv_per_token_bytes), snapped to power of 2
    """
    os_reserve_gb = round(max(2.5, machine.total_ram_gb * 0.20), 2)
    inference_budget_gb = round(machine.total_ram_gb - os_reserve_gb, 2)

    budget: list[ModelBudget] = []
    for m in models:
        arch = get_model_architecture(m.name)
        row = ModelBudget(
            name=m.name,
            size_gb=m.size_gb,
            arch_found=arch is not None,
            kv_per_token_mb=round(arch.kv_per_token_b / GB, 4) if arch else None,
            max_context=None,
            fits_budget=False,
        )
        if arch and m.size_gb < inference_budget_gb:
            room = (inference_budget_gb - m.size_gb) * GB
            max_ctx = math.floor(room / arch.kv_per_token_b)
            snap = None
            for c in (131072, 65536, 32768, 16384, 8192, 4096, 2048):
                if c <= max_ctx:
                    snap = c
                    break
            if snap is not None:
                row.max_context = snap
                row.fits_budget = True
        budget.append(row)

    return budget, os_reserve_gb, inference_budget_gb


def make_verdict(
    machine: Machine,
    ollama: OllamaState,
    budget: list[ModelBudget],
    os_reserve_gb: float,
    inference_budget_gb: float,
) -> Verdict:
    best = None
    for b in sorted(
        [b for b in budget if b.fits_budget],
        key=lambda b: (-b.max_context or 0, b.size_gb),
    ):
        best = b
        break

    actions: list[str] = []
    reason = ("a model fits inside the inference budget" if best
              else "no pulled model fits the inference budget on this machine")

    return Verdict(
        os_reserve_gb=os_reserve_gb,
        inference_budget_gb=inference_budget_gb,
        recommended_model=best.name if best else None,
        recommended_context=best.max_context if best else None,
        local_llm_viable=best is not None,
        reason=reason,
        actions=actions,
    )


def diagnose(machine: Optional[Machine] = None,
             ollama: Optional[OllamaState] = None,
             models: Optional[list[ModelInfo]] = None) -> dict:
    """Full diagnostic: machine, ollama, per-model budget, verdict.

    Returns a dict suitable for JSON serialization / CLI display.
    """
    if machine is None:
        machine = detect_machine()
    if ollama is None or models is None:
        o_state, o_models = detect_ollama()
        if ollama is None:
            ollama = o_state
        if models is None:
            models = o_models

    budget, os_reserve_gb, inference_budget_gb = compute_budget(machine, models)
    verdict = make_verdict(machine, ollama, budget, os_reserve_gb, inference_budget_gb)

    return {
        "machine": {
            "total_ram_gb": machine.total_ram_gb,
            "free_ram_gb": machine.free_ram_gb,
            "logical_cores": machine.logical_cores,
            "gpu_name": machine.gpu_name,
            "vram_gb": machine.vram_gb,
        },
        "ollama": {
            "installed": ollama.installed,
            "running": ollama.running,
            "version": ollama.version,
            "context_length": ollama.context_length,
            "app_present": ollama.app_present,
        },
        "models": [
            {
                "name": m.name,
                "size_gb": m.size_gb,
                "arch_found": b.arch_found,
                "kv_per_token_mb": b.kv_per_token_mb,
                "max_context": b.max_context,
                "fits_budget": b.fits_budget,
            }
            for m, b in zip(models, budget)
        ],
        "verdict": {
            "os_reserve_gb": verdict.os_reserve_gb,
            "inference_budget_gb": verdict.inference_budget_gb,
            "recommended_model": verdict.recommended_model,
            "recommended_context": verdict.recommended_context,
            "local_llm_viable": verdict.local_llm_viable,
            "reason": verdict.reason,
            "actions": verdict.actions,
        },
    }
