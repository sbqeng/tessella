# Contributing to Tessella

Thanks for helping. Tessella is in early development, so please open an issue before a large
change.

## Set up

```bash
python3 -m venv venv && source venv/bin/activate
pip install -e ".[all,dev]"
venv/bin/pytest
```

Tests never call a model: replace `tessella.integrations.llm._call` with a fake.

## Rules that matter

- Every failure stays explainable: a verdict cites evidence, and nothing is filed without a
  person's approval.
- Every outbound request goes through `net.client`; every model call through `integrations.llm`.
- Local models come first. Cloud models are optional and pass the data policy.
- Never commit a `tessella.yaml`: it is your own config. Change `config.py` and
  `tessella.example.yaml` instead.

Run `venv/bin/pytest` before opening a pull request. By contributing you agree your work is
licensed under Apache-2.0.

## Extending Tessella

Every stage has its own tests in `tests/`. Model calls are never made in tests: replace
`tessella.integrations.llm._call` with a fake, as `tests/test_model_policy.py` does.

**Add a report reader:** create a module in `src/tessella/collect/` with a class that has
`name`, `can_read(path) -> bool` and `read(path, redact_keys) -> list[Case]`, expose it as
`READER`, and add it to `_report_readers()` in `collect/base.py`. Put screenshots on
`Case.screenshots` with the helpers in `collect/attachments.py`, and redact text with
`redact_text`.

**Add a probe check:** write a function in `probe/oracles.py` that takes a `Result` and returns a
`Finding` or `None`, and add it to `ORACLES`.

**Add a model call:** always go through `integrations.llm.complete(role, settings, ...)` and
declare the data classes the payload contains. Never call a model library directly.

**Add network access:** always use `net.client(allow)`. Never create an HTTP client directly.
