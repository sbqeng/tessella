---
name: deps-update
description: Add, remove or upgrade a dependency in Tessella safely: put it in the right extra, regenerate requirements.lock with hashes, run pip-audit and the tests, and check the container image still builds. Use for any change to pyproject.toml dependencies or when pip-audit reports a vulnerable package.
---

# Dependencies

Tessella keeps its base install small; optional features sit behind extras (`llm`, `queue`,
`vision`, `html`, `vectors`, `mcp`). The container image installs from `requirements.lock`
with `--require-hashes`, so a changed dependency must be re-locked or the image breaks.

## Steps

1. **Is it needed?** Prefer the standard library. A package for one small function is not worth
   another thing that can be attacked or break.
2. **Right place:** base dependency only if every user needs it; otherwise an extra, loaded
   through `tessella/extras.py` (which names the pip command when it is missing). Tools only
   for development go in `dev`.
3. **Pin sensibly** in `pyproject.toml` (a minimum version, with a reason if it matters).
4. **Regenerate the lock file** with the command at the top of `requirements.lock`:
   `uv pip compile pyproject.toml --extra queue --extra html --extra vision --extra mcp --generate-hashes --python-version 3.12 --universal --no-header -o requirements.lock`
5. **Scan:** `venv/bin/pip-audit --disable-pip --no-deps -r requirements.lock`. A finding means
   upgrade the package, or write down why it does not apply.
6. **Test:** `venv/bin/pytest -q`, and the tests of the extra if there is one.
7. **Image:** `docker build .` (or say it could not be built here and why).

## Never

- Leave the lock file out of date.
- Add a package that fetches code at install or run time from a place you cannot name.
- Bump a version only to silence a scan without reading what changed.
