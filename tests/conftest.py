"""Shared test setup: no test starts a model server, and each test gets its own reply cache."""

import pytest

from tessella.llm import local as local_llm
from tessella.llm import ollama as ollama_runtime
from tessella.llm import reply_cache
from tessella.memory import decisions_file


@pytest.fixture(autouse=True)
def _private_reply_cache(tmp_path, monkeypatch):
    """Each test gets its own model reply cache, so a reply cached by one test can never
    answer another, and nothing is written under the working directory."""
    real_db = reply_cache._db
    monkeypatch.setattr(reply_cache, "_db", lambda path: real_db(str(tmp_path / "replies.sqlite")))


@pytest.fixture(autouse=True)
def _no_model_server(monkeypatch):
    """Tests never start a real Ollama server, even on a machine that has one installed."""
    def refuse(*_, **__):
        """Fail loudly if anything tries to start Ollama during a test."""
        raise RuntimeError("tests do not start Ollama")

    monkeypatch.setattr(ollama_runtime, "ensure_running", refuse)


@pytest.fixture(autouse=True)
def _no_model_warm_up(monkeypatch):
    """Tests never warm a real model: triage and eval call local_llm.warm, which would post
    to an Ollama already running on this machine and wait for it to load the model."""

    monkeypatch.setattr(local_llm, "warm", lambda *_, **__: None)


@pytest.fixture(autouse=True)
def _no_decisions_file(monkeypatch):
    """Tests never write tessella-decisions.jsonl into the working directory. A test of the
    file itself sets ENABLED back to True."""

    monkeypatch.setattr(decisions_file, "ENABLED", False)
