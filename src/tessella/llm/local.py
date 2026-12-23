"""Talks to local model servers directly, through net.py, so local traffic obeys the
allowlist like everything else and needs no LiteLLM. Two dialects:

- Ollama's own /api/chat, which takes a JSON schema in `format` and keeps the model loaded
  for `keep_alive`;
- the OpenAI-style /v1/chat/completions that llama.cpp server, vLLM and LM Studio speak
  on your own machine, with the schema in `response_format`.

Called only by the `llm` package, after the policy check and the audit record.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from typing import TYPE_CHECKING

from tessella.config import OLLAMA_PROVIDERS, ModelSettings
from tessella.llm import thinking
from tessella.safety import net
from tessella.safety.fail_open import quietly

log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from tessella.llm.thinking import Call


def _ok(r, model: ModelSettings) -> None:
    """Raise on an error answer from the model server; a 404 for a model it does not have says so in
    plain words."""
    if r.status_code == 404:
        raise RuntimeError(f"the model {model.name} is not on the model server at {base_url(model)}: "
                           "run tessella models pull")
    r.raise_for_status()

def headers(model: ModelSettings) -> dict[str, str]:
    """The API key header for a shared model server (vLLM `--api-key`, or Ollama behind a
    proxy that checks one). The key is read from the environment, never from the config."""
    if not model.api_key_env:
        return {}
    key = os.environ.get(model.api_key_env)
    if not key:
        raise RuntimeError(f"model server key missing: set the {model.api_key_env} "
                           "environment variable")
    return {"Authorization": f"Bearer {key}"}


DEFAULT_URL = "http://127.0.0.1:11435"  # the project's own Ollama (ollama.port)


def base_url(model: ModelSettings) -> str:
    """The model server's address without a trailing slash; the project's Ollama when none is
    set."""
    return (model.base_url or DEFAULT_URL).rstrip("/")


def _ollama_messages(messages: list[dict]) -> list[dict]:
    """Chat messages in the shape Ollama's own API wants: the text of each message as its content,
    and its images as a separate list of base64 strings."""
    out = []
    for m in messages:
        content = m["content"]
        if isinstance(content, str):
            out.append({"role": m["role"], "content": content})
            continue
        text = "\n".join(p["text"] for p in content if p.get("type") == "text")
        images = [p["image_url"]["url"].split(",", 1)[1] for p in content
                  if p.get("type") == "image_url"]
        out.append({"role": m["role"], "content": text, **({"images": images} if images else {})})
    return out


@dataclass
class Chat:
    """One chat request to a local server: the messages, the JSON schema the reply must keep
    to (if any), and the temperature."""

    messages: list[dict]
    schema: dict | None = None
    temperature: float = 0


def _ollama_body(model: ModelSettings, request: Chat) -> dict:
    """The body of an Ollama /api/chat call, with the model's own options."""
    options: dict = {"temperature": request.temperature}
    if model.num_ctx:
        options["num_ctx"] = model.num_ctx
    body: dict = {"model": model.name, "messages": _ollama_messages(request.messages), "stream": False,
                  "options": options}
    if model.think is not None:
        body["think"] = model.think
    if model.keep_alive:
        body["keep_alive"] = model.keep_alive
    if request.schema:
        body["format"] = request.schema
    return body


def ollama_chat(model: ModelSettings, request: Chat, allow: list[str], watch: Call | None = None) -> tuple[str, int]:
    """One chat call to Ollama's own API. Returns (reply, tokens). `watch` (--show-thinking)
    streams the reply so its thinking is shown as it arrives; --show-thinking also sends
    think: true, whatever the config says."""
    model = thinking.effective(model)
    body = _ollama_body(model, request)
    if watch is not None and watch.live:
        return _ollama_stream(model, body, allow, watch)
    with net.client(allow, timeout=model.timeout_s, headers=headers(model)) as c:
        r = c.post(f"{base_url(model)}/api/chat", json=body)
        _ok(r, model)
        data = r.json()
    tokens = (data.get("prompt_eval_count") or 0) + (data.get("eval_count") or 0)
    if watch is not None:
        watch.think((data.get("message") or {}).get("thinking") or "")
    return (data.get("message") or {}).get("content") or "", tokens


def _ollama_stream(model: ModelSettings, body: dict, allow: list[str],
                   watch: Call) -> tuple[str, int]:
    """Ollama's NDJSON stream: thinking chunks go to `watch`, content is collected, and the
    token counts come from the final `done` chunk."""
    body = {**body, "stream": True}
    content: list[str] = []
    last: dict = {}
    with (net.client(allow, timeout=model.timeout_s, headers=headers(model)) as c,
          c.stream("POST", f"{base_url(model)}/api/chat", json=body) as r):
        _ok(r, model)
        for line in r.iter_lines():
            if not line.strip():
                continue
            chunk = json.loads(line)
            if chunk.get("error"):
                raise RuntimeError(f"ollama: {chunk['error']}")
            message = chunk.get("message") or {}
            watch.think(message.get("thinking") or "")
            if message.get("content"):
                watch.answer()
                content.append(message["content"])
            if chunk.get("done"):
                last = chunk
    watch.prompt_tokens = last.get("prompt_eval_count") or 0
    watch.eval_tokens = last.get("eval_count") or 0
    return "".join(content), watch.prompt_tokens + watch.eval_tokens


def openai_chat(model: ModelSettings, request: Chat, allow: list[str]) -> tuple[str, int]:
    """One chat call to an OpenAI-compatible server (vLLM, llama.cpp, LM Studio). Returns (reply,
    tokens). These servers show no thinking, so there is nothing to watch."""
    base = base_url(model)
    url = f"{base}/chat/completions" if base.endswith("/v1") else f"{base}/v1/chat/completions"
    body: dict = {"model": model.name, "messages": request.messages, "temperature": request.temperature}
    if request.schema:
        body["response_format"] = {"type": "json_schema",
                                   "json_schema": {"name": "reply", "schema": request.schema}}
    with net.client(allow, timeout=model.timeout_s, headers=headers(model)) as c:
        r = c.post(url, json=body)
        _ok(r, model)
        data = r.json()
    text = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    return text, (data.get("usage") or {}).get("total_tokens") or 0


def chat(model: ModelSettings, request: Chat, allow: list[str], watch: Call | None = None) -> tuple[str, int]:
    """One chat call to a local server, Ollama's own API or the OpenAI-compatible one. Returns
    (reply, tokens)."""
    if model.provider in OLLAMA_PROVIDERS:
        return ollama_chat(model, request, allow, watch)
    return openai_chat(model, request, allow)


def embed(model: ModelSettings, texts: list[str], allow: list[str]) -> list[list[float]]:
    """One vector per text: Ollama /api/embed, or /v1/embeddings on other local servers."""
    base = base_url(model)
    with net.client(allow, timeout=model.timeout_s, headers=headers(model)) as c:
        if model.provider in OLLAMA_PROVIDERS:
            r = c.post(f"{base}/api/embed", json={"model": model.name, "input": texts,
                                                  **({"keep_alive": model.keep_alive}
                                                     if model.keep_alive else {})})
            _ok(r, model)
            return r.json()["embeddings"]
        url = f"{base}/embeddings" if base.endswith("/v1") else f"{base}/v1/embeddings"
        r = c.post(url, json={"model": model.name, "input": texts})
        _ok(r, model)
        return [d["embedding"] for d in sorted(r.json()["data"], key=lambda d: d["index"])]


def generate_stats(model: ModelSettings, prompt: str, allow: list[str],
                   max_tokens: int = 128) -> dict:
    """One timed Ollama generation for `tessella models bench`: load, prompt and generation
    speed as Ollama reports them (durations are in nanoseconds)."""
    body = {"model": model.name, "prompt": prompt, "stream": False,
            "options": {"temperature": 0, "num_predict": max_tokens,
                        **({"num_ctx": model.num_ctx} if model.num_ctx else {})}}
    if model.think is not None:
        body["think"] = model.think
    with net.client(allow, timeout=model.timeout_s, headers=headers(model)) as c:
        r = c.post(f"{base_url(model)}/api/generate", json=body)
        _ok(r, model)
        d = r.json()
    return {"load_s": (d.get("load_duration") or 0) / 1e9,
            "prompt_tokens": d.get("prompt_eval_count") or 0,
            "prompt_tps": _per_second(d.get("prompt_eval_count"), d.get("prompt_eval_duration")),
            "gen_tokens": d.get("eval_count") or 0,
            "gen_tps": _per_second(d.get("eval_count"), d.get("eval_duration"))}


def _per_second(count: int | None, nanoseconds: int | None) -> float | None:
    """Tokens per second from a count and a duration in nanoseconds, or None."""
    return count / (nanoseconds / 1e9) if count and nanoseconds else None


def warm(model: ModelSettings, allow: list[str]) -> None:
    """Load an Ollama model before the first real call, so cluster one does not pay the
    load time inside its timeout. Sends no data. Best effort: any failure is ignored and
    the real call reports it."""
    if model.provider not in OLLAMA_PROVIDERS:
        return
    def load() -> None:
        """Ask the server to load the model now, with no prompt."""
        with net.client(allow, timeout=model.timeout_s, headers=headers(model)) as client:
            client.post(f"{base_url(model)}/api/generate",
                        json={"model": model.name, "keep_alive": model.keep_alive or "5m"})

    quietly("warming up the model", load, None)  # an optimisation only
