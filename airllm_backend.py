"""Optional AirLLM chat adapter. Dependencies load only when selected.

AirLLM streams model layers from disk to reduce accelerator memory use. This is
useful when GPU VRAM is the constraint; it is not a model-weight compressor or
a way to fit a large inference stack into 4 GB of total system RAM.
"""

from __future__ import annotations

import importlib.util
import os
import threading
from typing import Iterator


MODEL_ENV = "LOCALPALACE_AIRLLM_MODEL"
_MODEL = None
_MODEL_PATH = None
_MODEL_LOCK = threading.Lock()


def configured_model() -> str:
    return os.environ.get(MODEL_ENV, "").strip()


def is_available() -> bool:
    return bool(configured_model() and importlib.util.find_spec("airllm"))


def display_name() -> str:
    path = configured_model()
    if not path:
        return ""
    return f"airllm:{os.path.basename(path.rstrip('/\\')) or path}"


def _load_model():
    global _MODEL, _MODEL_PATH
    path = configured_model()
    if not path:
        raise RuntimeError(f"Set {MODEL_ENV} to a local model directory or Hugging Face model ID.")
    with _MODEL_LOCK:
        if _MODEL is not None and _MODEL_PATH == path:
            return _MODEL
        try:
            from airllm import AutoModel
        except ImportError as exc:
            raise RuntimeError(
                "AirLLM is not installed. Install LocalPalace's optional AirLLM extra "
                "on a machine with enough system RAM and disk space."
            ) from exc
        _MODEL = AutoModel.from_pretrained(path)
        _MODEL_PATH = path
        return _MODEL


def stream_chat(messages: list[tuple[str, str]], max_new_tokens: int = 512) -> Iterator[str]:
    """Generate plain text chunks. Tool calling and embeddings stay on Ollama."""
    from transformers import TextIteratorStreamer

    model = _load_model()
    tokenizer = model.tokenizer
    if hasattr(tokenizer, "apply_chat_template"):
        prompt = tokenizer.apply_chat_template(
            [{"role": role, "content": content} for role, content in messages],
            tokenize=False,
            add_generation_prompt=True,
        )
    else:
        prompt = "\n".join(f"{role}: {content}" for role, content in messages) + "\nassistant:"

    inputs = tokenizer(prompt, return_tensors="pt", truncation=True, max_length=2048)
    input_ids = inputs["input_ids"].to(model.device)
    streamer = TextIteratorStreamer(tokenizer, skip_prompt=True, skip_special_tokens=True)
    errors: list[BaseException] = []

    def generate() -> None:
        try:
            model.generate(
                input_ids,
                max_new_tokens=max_new_tokens,
                use_cache=True,
                streamer=streamer,
            )
        except BaseException as exc:  # propagate worker failures to the websocket
            errors.append(exc)
            streamer.end()

    worker = threading.Thread(target=generate, name="localpalace-airllm-generate", daemon=True)
    worker.start()
    try:
        for text in streamer:
            if text:
                yield text
    finally:
        worker.join(timeout=1)
    if errors:
        raise RuntimeError(f"AirLLM generation failed: {errors[0]}") from errors[0]
