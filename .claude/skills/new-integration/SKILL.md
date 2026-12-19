---
name: new-integration
description: Add a new test-report reader, board, log server, probe check, investigator tool, board check or model role the way Tessella expects (one small module plus one entry in an existing table), never as a new if/elif branch. Use when someone asks to support another framework, tracker, log system or tool.
---

# New integration

Tessella grows through tables, not branches. Each kind of integration has one place that lists
the known ones; adding one is a new small module and one line there.

| To add | Write | Register in |
|---|---|---|
| A test-report format | `collect/<name>.py` with a `READER` (`can_read`, `read`) | the list in `collect/base.py` |
| A trace or recording format | a reader with the same shape | the flows list in `collect/base.py` |
| A board (tracker) | `board/<name>.py` with a class that follows `board/port.py`'s `Board` | `board/adapters.py` (`board_for`) and the board check table `_CHECKS` in `board/check.py` |
| A log source | a function `from_<name>` in `investigate/logs.py` | `_LOG_SERVERS` |
| An investigator tool | a plain function in `investigate/tools.py` | `TOOLS` (only tools that can work for the case) |
| A probe check | a function in `probe/oracles.py` | `ORACLES` |
| A model role | settings in `config.py` | `llm/__init__.py` roles |
| An optional Python package | a loader in `extras.py` | its extra in `pyproject.toml` |

## Rules

- **No `if kind == ...` branch** anywhere else. If you find yourself writing one, the table is
  missing.
- Depend on small interfaces and pass collaborators in. Do not import another module's
  `_private` names.
- Calls out use `safety.net.client` (the allowlist). The new host goes in `network.allow` in
  the **example** config (`tessella.example.yaml`), never in the user's `tessella.yaml`.
- Secrets are env var names in config (`..._env`), never values.
- A failure of the integration must not stop a run: use `safety.fail_open.quietly` where it
  must fail open, or let a narrow error rise to the caller that can handle it.
- Read untrusted text as data: escape, redact and bound its size.

## Tests and docs

- A test with a small fixture file in `tests/fixtures/` (for a reader) or `respx` mocks (for a
  service). Tests never call a real service or model.
- A docstring on the module saying what it reads or talks to and what it does when that fails.
- A line in the README's supported list and in `tessella.example.yaml` if there are settings.

## Finish with

`security-gate`, `pr-quality`, `plain-english-review`, and the `demo-cycle` skill when the
integration changes what triage sees.
