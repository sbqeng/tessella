"""The only way Tessella talks to a language model. Every call, local or cloud, goes through
`complete` (a text reply), `complete_json` (a reply checked against a schema) or `embed`.

Before each call, `authorize_call` checks, in order:
1. the role (reader, vision, fixer, embedder) is configured;
2. for a cloud model, the data policy lets every kind of data in the call leave the network;
3. the model's host is on the network allowlist;
4. if the role says approve_each_call, a person approved this call (PLANNED: nothing asks a
   person yet, so such a call is always refused; TODO(approval): add the prompt).
Then the call is written to the audit log: where it went, which kinds of data, its size and hash.

Local models (Ollama, llama.cpp server, vLLM, LM Studio) are called directly through net.py
(`llm/local.py`). LiteLLM is only used for cloud roles: `pip install tessella[llm]`.
LiteLLM makes its own HTTP calls, which do not go through net.client yet.

Tests replace `_ask_model` and `_embed_texts`, so no test ever calls a model.
"""

from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import threading
import time
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

from pydantic import BaseModel

from tessella import extras
from tessella.config import OLLAMA_PROVIDERS, ModelSettings, Settings
from tessella.llm import local as local_llm
from tessella.llm import reply_cache, thinking
from tessella.safety import net
from tessella.safety.fail_open import noting_failure


class DataClass(StrEnum):
    """A kind of data a model call carries. The data policy says which kinds may go to a
    cloud model; everything else stays inside the network."""

    raw_logs = "raw_logs"
    stack_traces = "stack_traces"
    screenshots = "screenshots"
    test_data = "test_data"
    evidence_excerpts = "evidence_excerpts"  # redacted log and stack lines gathered as evidence
    redacted_summary = "redacted_summary"  # titles, categories, one-line evidence summaries
    failing_test_file = "failing_test_file"
    diff_hunk = "diff_hunk"
    source_code = "source_code"


class PolicyViolation(RuntimeError):
    """A model call the settings do not allow: the role is missing, the data may not leave,
    the host is not allowed, or a person did not approve it."""


# A function shown a one-line summary of a call; it returns True if a person approves it.
Approver = Callable[[str], bool]


@dataclass
class Prompt:
    """One request to a model: the instructions (`system`), the question (`user`), the kinds
    of data it carries (for the data policy), and optionally images, earlier turns (a reply
    and the correction asked for it), the temperature, and who approves the call."""

    system: str
    user: str
    data_classes: list[DataClass]
    images: list[str] = field(default_factory=list)
    history: list[dict] = field(default_factory=list)
    temperature: float = 0
    approver: Approver | None = None

# The host a cloud provider's API lives on, when the role gives no base_url.
PROVIDER_HOSTS = {
    "anthropic": "api.anthropic.com",
    "openai": "api.openai.com",
    "gemini": "generativelanguage.googleapis.com",
    "mistral": "api.mistral.ai",
}
ROLES = ("reader", "vision", "fixer", "embedder")
_RETRY_PROMPT = "Reply again with one JSON object only, matching the schema."
_ERROR_CHARS = 400  # how much of a validation error the model is shown when asked to retry


# --- Policy and audit --------------------------------------------------------------------


def model_host(model: ModelSettings) -> str | None:
    """The host (with its port, if any) a role's calls go to, or None if it is not known."""
    if model.base_url:
        parts = urlsplit(model.base_url)
        return f"{parts.hostname}:{parts.port}" if parts.port else parts.hostname
    return PROVIDER_HOSTS.get(model.provider)


def authorize_call(role: str, settings: Settings, data_classes: list[DataClass],
                   approver: Approver | None = None) -> ModelSettings:
    """The role's model settings, if this call is allowed. Raises PolicyViolation if not."""
    model = settings.models.get(role)
    if model is None:
        raise PolicyViolation(f"model role '{role}' is not configured")
    if model.is_cloud:
        blocked = [d for d in data_classes if not settings.data_policy.allows(d)]
        if blocked:
            raise PolicyViolation(
                f"'{role}' is a cloud model; the data policy keeps {', '.join(blocked)} inside the network")
    host = model_host(model)
    if host is None or not net.is_allowed(f"https://{host}", settings.network.allow):
        raise PolicyViolation(f"model host {host or '(unknown)'} is not in network.allow")
    if model.approve_each_call:
        summary = f"{role} -> {model.provider}/{model.name} with {', '.join(data_classes)}"
        if approver is None or not approver(summary):
            raise PolicyViolation(f"call to '{role}' needs approval and was not approved")
    return model


def write_audit_record(settings: Settings, role: str, model: ModelSettings, prompt: Prompt) -> None:
    """Add one line to the audit log for a call about to be made. The text sent is kept only
    if data_policy.audit_payloads is on; otherwise only its size and hash."""
    payload = "\n".join([prompt.system, prompt.user, *(str(m["content"]) for m in prompt.history)]
                         if prompt.system else [prompt.user])
    data_classes, images = prompt.data_classes, prompt.images
    record = {
        "at": datetime.now(UTC).isoformat(),
        "role": role,
        "location": "cloud" if model.is_cloud else "local",
        "provider": model.provider,
        "model": model.name,
        "host": model_host(model),
        "data_classes": [str(d) for d in data_classes],
        "chars": len(payload),
        "images": len(images),
        "sha256": hashlib.sha256(payload.encode()).hexdigest(),
        "approved_by_human": model.approve_each_call,
    }
    if settings.data_policy.audit_payloads:
        record["payload"] = payload
    path = Path(settings.data_policy.audit_log)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps(record) + "\n")


def describe_roles(settings: Settings) -> list[tuple[str, str]]:
    """Each role and where it runs, e.g. ("reader", "ollama/qwen3.5 (local)"), for `tessella doctor`."""
    out = []
    for role in ROLES:
        model = settings.models.get(role)
        if model is None:
            out.append((role, "not configured"))
            continue
        where = "cloud" if model.is_cloud else "local"
        extra = ", asks before each call" if model.approve_each_call else ""
        out.append((role, f"{model.provider}/{model.name} ({where}{extra})"))
    return out


# --- Time spent waiting on models ----------------------------------------------------------

_model_seconds = 0.0
_model_seconds_lock = threading.Lock()


def model_seconds() -> float:
    """Total seconds this process has spent waiting on model calls. Triage reads it before
    and after a run to record how much of the run was model time."""
    return _model_seconds


def _add_model_time(started: float) -> None:
    """Add the time since `started` to the process's model time."""
    global _model_seconds
    with _model_seconds_lock:
        _model_seconds += time.monotonic() - started


# --- Recording calls for `tessella eval` ---------------------------------------------------

# `tessella eval` sets this to a function that keeps every model call it makes, exactly as
# sent and answered (evaluate.CallLog). None everywhere else, so triage records nothing.
eval_recorder: ContextVar[Callable[[dict], None] | None] = ContextVar("eval_recorder", default=None)
# The last reply before its thinking was removed, and that thinking, for the eval recorder.
_last_reply: ContextVar[tuple[str, str] | None] = ContextVar("last_reply", default=None)


class _SilentThinking:
    """Collects a call's thinking without printing it, for the eval recorder. It stands in
    for a thinking.Call when --show-thinking is off."""

    live = False

    def __init__(self) -> None:
        self.parts: list[str] = []
        self.prompt_tokens: int | None = None
        self.eval_tokens: int | None = None

    def think(self, text: str) -> None:
        """Keep a piece of thinking as it arrives."""
        if text:
            self.parts.append(text)

    def answer(self) -> None:
        """The answer started; nothing to do when nothing is printed."""

    def thoughts(self) -> list[str]:
        """The pieces of thinking received so far."""
        return self.parts


def _image_description(path: str) -> str:
    """What the eval log shows instead of an image: its file name, type and size."""
    try:
        size = f"{Path(path).stat().st_size} bytes"
    except OSError:
        size = "size unknown"
    return f"[image {Path(path).name}, {mimetypes.guess_type(path)[0] or 'image/png'}, {size}]"


def _messages_without_images(messages: list[dict], images: list[str]) -> list[dict]:
    """`messages` with each image replaced by a description, so the eval log stays readable."""
    out = []
    for m in messages:
        content = m["content"]
        if isinstance(content, list):
            pics = iter(images)
            content = [p if p.get("type") == "text"
                       else {"type": "image", "placeholder": _image_description(next(pics, "?"))}
                       for p in content]
        out.append({**m, "content": content})
    return out


def _record_for_eval(call: dict, **result) -> None:
    """Hand one finished call to the eval recorder, if `tessella eval` is running."""
    record = eval_recorder.get()
    if record is None:
        return
    record({"role": call["role"], "model": f"{call['model'].provider}/{call['model'].name}",
            "schema": (call["schema"] or {}).get("title"),
            "messages": _messages_without_images(call["messages"], call["images"]), **result})


# --- Calling the model ---------------------------------------------------------------------


def litellm_options(model: ModelSettings, temperature: float = 0) -> dict:
    """Keyword arguments for litellm.completion (cloud roles), including Ollama-only options."""
    options: dict = {"model": f"{model.provider}/{model.name}", "api_base": model.base_url,
                     "temperature": temperature, "timeout": model.timeout_s}
    if model.provider in OLLAMA_PROVIDERS:
        if model.think is not None:
            options["think"] = model.think
        if model.num_ctx:
            options["num_ctx"] = model.num_ctx
    return options


def _send_to_server(model: ModelSettings, request: local_llm.Chat, allow: list[str] | None,
                    watch: thinking.Call | _SilentThinking | None) -> tuple[str, int]:
    """Send the messages to a local server directly, or to a cloud model through LiteLLM.
    Returns (reply text with any thinking still in it, tokens used)."""
    if not model.is_cloud:
        return local_llm.chat(model, request, allow or [], watch)
    response = extras.litellm().completion(messages=request.messages, **litellm_options(model, request.temperature))
    usage = getattr(response, "usage", None)
    return response.choices[0].message.content or "", getattr(usage, "total_tokens", 0) or 0


def _nothing_to_note(error: Exception) -> None:
    """For a model call nobody is watching: its failure needs no progress line."""


def _ask_model(model: ModelSettings, messages: list[dict], schema: dict | None = None,
               temperature: float = 0, allow: list[str] | None = None) -> tuple[str, int]:
    """One model call, with no policy check: `complete` does that first. Tests replace this
    function. With --show-thinking the model's thinking is printed as it arrives."""
    watch = thinking.watch(model)
    silent = _SilentThinking() if watch is None and eval_recorder.get() is not None else None
    with noting_failure(watch.fail if watch is not None else _nothing_to_note):
        text, tokens = _send_to_server(model, local_llm.Chat(messages, schema, temperature), allow,
                                       watch or silent)
    if watch is not None:
        watch.finish(text, tokens)
    if eval_recorder.get() is not None:
        parts = [*(watch or silent).thoughts(), *thinking.think_blocks(text)]
        _last_reply.set((text, "\n".join(p.strip() for p in parts if p.strip())))
    return thinking.strip_thinking(text), tokens


def _image_message_part(path: str) -> dict:
    """An image file as one part of a chat message (a base64 data URL)."""
    mime = mimetypes.guess_type(path)[0] or "image/png"
    data = base64.b64encode(Path(path).read_bytes()).decode()
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{data}"}}


def _chat_messages(system: str, user: str, images: list[str], history: list[dict]) -> list[dict]:
    """The system prompt, the user's message with its images, then any earlier turns."""
    content: str | list[dict] = user
    if images:
        content = [{"type": "text", "text": user}, *(_image_message_part(p) for p in images)]
    return [{"role": "system", "content": system}, {"role": "user", "content": content}, *history]


def _cached_reply(settings: Settings, call: dict, temperature: float) -> tuple[str | None, str | None]:
    """(cache key, cached reply). Only temperature-0 calls are cached: they answer the same
    prompt the same way. No key when the cache is off."""
    if not (settings.cache.enabled and temperature == 0):
        return None, None
    key = reply_cache.key(call["model"], call["messages"], call["schema"])
    hit = reply_cache.get(settings.cache.path, key)
    return key, hit[0] if hit is not None else None


def _timed_call(settings: Settings, call: dict, temperature: float) -> tuple[str, int]:
    """Ask the model, count the time spent waiting and report the call to the eval recorder."""
    started = time.monotonic()
    role_token = thinking.role.set(call["role"])
    _last_reply.set(None)

    def record_failure(error: Exception) -> None:
        """Tell the eval recorder the call failed, and why."""
        _record_for_eval(call, reply="", thinking="", tokens=0, cached=False,
                         seconds=round(time.monotonic() - started, 2), error=f"{type(error).__name__}: {error}")

    try:
        with noting_failure(record_failure):
            text, tokens = _ask_model(call["model"], call["messages"], schema=call["schema"],
                                      temperature=temperature, allow=settings.network.allow)
    finally:
        thinking.role.reset(role_token)
        _add_model_time(started)
    raw, thought = _last_reply.get() or (text, "")
    _record_for_eval(call, reply=raw, thinking=thought, tokens=tokens, cached=False,
                     seconds=round(time.monotonic() - started, 2))
    return text, tokens


def complete(role: str, settings: Settings, prompt: Prompt, schema: dict | None = None) -> tuple[str, int]:
    """Ask the role's model and return (reply text, tokens used), after the policy check and
    the audit record.

    `schema` asks the server to keep the reply to that JSON schema (local servers). A
    temperature-0 call whose exact prompt was answered before comes from the reply cache:
    no model is asked, nothing is audited and no tokens are spent."""
    if prompt.images and DataClass.screenshots not in prompt.data_classes:
        prompt = replace(prompt, data_classes=[*prompt.data_classes, DataClass.screenshots])
    model = thinking.effective(authorize_call(role, settings, prompt.data_classes, prompt.approver), role)
    call = {"role": role, "model": model, "schema": schema, "images": prompt.images,
            "messages": _chat_messages(prompt.system, prompt.user, prompt.images, prompt.history)}
    cache_key, cached = _cached_reply(settings, call, prompt.temperature)
    if cached is not None:
        thinking.cached(model)
        _record_for_eval(call, reply=cached, thinking="", tokens=0, seconds=0.0, cached=True)
        return cached, 0
    write_audit_record(settings, role, model, prompt)
    text, tokens = _timed_call(settings, call, prompt.temperature)
    if cache_key is not None:
        reply_cache.put(settings.cache.path, cache_key, text, tokens)
    return text, tokens


def outermost_json(text: str) -> str:
    """The outermost {...} of a reply; models sometimes wrap JSON in prose or code fences."""
    return text[text.find("{"): text.rfind("}") + 1]


def complete_json[T: BaseModel](role: str, settings: Settings, prompt: Prompt, reply_type: type[T],
                                coerce: Callable[[dict], dict] | None = None) -> tuple[T | None, str, int]:
    """Ask for a reply that validates as `reply_type`, with its JSON schema enforced by the
    server where it can be. A reply that still fails validation gets one retry that shows the
    model its own reply and the error. `coerce` repairs near-misses first (a list where a
    string belongs, 80 for 0.8). Returns (parsed reply or None, last raw reply, tokens)."""
    schema = reply_type.model_json_schema()
    attempt = replace(prompt, history=[])
    raw, total = "", 0
    for _ in range(2):
        raw, tokens = complete(role, settings, attempt, schema)
        total += tokens
        try:
            data = json.loads(outermost_json(raw))
            return reply_type.model_validate(coerce(data) if coerce else data), raw, total
        except ValueError as exc:  # bad JSON; a ValidationError is a ValueError too
            attempt = replace(prompt, history=[
                {"role": "assistant", "content": raw},
                {"role": "user", "content": f"That reply was not valid: {str(exc)[:_ERROR_CHARS]}\n"
                                            + _RETRY_PROMPT}])
    return None, raw, total


# --- Embeddings ----------------------------------------------------------------------------


def embed(settings: Settings, texts: list[str], data_classes: list[DataClass],
          approver: Approver | None = None) -> list[list[float]]:
    """One vector per text from the `embedder` role, after the policy check and the audit
    record. The failure text it embeds is evidence, so the default data policy refuses a
    cloud embedder."""
    model = authorize_call("embedder", settings, data_classes, approver)
    write_audit_record(settings, "embedder", model, Prompt("", "\n".join(texts), data_classes))
    started = time.monotonic()
    try:
        return _embed_texts(model, texts, settings.network.allow)
    finally:
        _add_model_time(started)


def _embed_texts(model: ModelSettings, texts: list[str], allow: list[str]) -> list[list[float]]:
    """One embedding call, with no policy check: `embed` does that first. Tests replace it."""
    if not model.is_cloud:
        return local_llm.embed(model, texts, allow)
    response = extras.litellm().embedding(model=f"{model.provider}/{model.name}", input=texts,
                                 api_base=model.base_url, timeout=model.timeout_s)
    return [d["embedding"] for d in response.data]
