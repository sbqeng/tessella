---
name: security-gate
description: A fast security check of a change against the OWASP Top 10 (2025), tuned to how Tessella works, plus a script for the greppable patterns, bandit and pip-audit. Use on every change before commit or push, when code touches downloads, files, subprocesses, HTML or Markdown output, web routes, secrets, the network or model input. For a deep full review use the security-audit skill instead.
---

# Security gate

The short check that runs every time. (`security-audit` is the deep review, run when someone asks
for one.) The standard is the OWASP Top 10:2025: https://owasp.org/Top10/2025/

Tessella reads untrusted text all day: test names, error messages, logs, model replies,
downloaded CI files. **Assume all of it is hostile.** It also holds tokens for Jira, GitHub and
CI, and can file tickets, so the question for every change is: *can untrusted input make
Tessella do something the user did not approve?*

## 1. The mechanical part

```bash
venv/bin/python .claude/skills/security-gate/gate.py            # files changed since origin/master
venv/bin/python .claude/skills/security-gate/gate.py --all
venv/bin/bandit -q -c pyproject.toml -r src
venv/bin/pip-audit --disable-pip -r requirements.lock --ignore-vuln CVE-2026-137940
```

The gate flags: shell calls, `eval`/`exec`, `pickle`/`yaml.load`, `verify=False`, weak hashes not
marked `usedforsecurity=False`, HTTP requests that skip the allowlist (`safety.net.client` is the
only door), SQL built with f-strings, a secret passed to a print or log, `innerHTML`, HTML
escaping turned off, listening on every network card, and archive extraction without a filter.
A line that is safe on purpose carries `# gate: ok - <the reason>` on it or the line above.

## 2. The judged part: walk the ten, against the diff

| OWASP 2025 | Ask of this change (Tessella's version) |
|---|---|
| **A01 Broken access control** | Does a new route decide anything on GET? (Never: GET only reads; decisions are POST with the form token `app.state.csrf`.) Does a file route serve only what it must (images by suffix, reports only from `inputs.reports`)? Does a path from data stay inside its folder (`is_relative_to`, `_safe_path`)? Does `Decision.by` still come from the sign-in? |
| **A02 Security misconfiguration** | Does anything listen beyond loopback without reviewers and HTTPS? Are the trusted-host check, `nosniff` and `Content-Security-Policy: sandbox` still applied? Is a new config key strict (unknown keys rejected) and safe by default? Is a new port published in the Dockerfile and compose files on purpose? |
| **A03 Software supply chain failures** | New dependency: needed, maintained, in the right extra, locked with hashes (`requirements.lock`) and clean in `pip-audit`? New GitHub Action or plugin: pinned to a version or commit? A download: https only, a known CI host or `network.allow`? |
| **A04 Cryptographic failures** | Secrets only as env var *names* in config, never values, never printed, never in the audit log. Redaction applied before anything leaves the machine (`redact`, `redact_image.for_upload`). TLS not weakened. |
| **A05 Injection** | SQL with `?` placeholders. Subprocess as a list, user text through `shlex.quote`. HTML through `escape_html`, `textContent`, `_json_for_script`. Text placed in a Markdown comment made inert (`_one_line`). Jira search text escaped. **Prompt injection:** failure text goes to the model as evidence only; the investigator's tools are plain code and no model reply can run a command, file a ticket or edit a file. |
| **A06 Insecure design** | Nothing is filed without approval. Doubt never re-files (fail open means "do nothing", not "do it again"). A fixer patch is applied only in a temporary copy. A new feature has its trust boundary written down in a docstring. |
| **A07 Authentication failures** | Reviewer passwords are env var names. A token goes only to the provider's own hosts. No new way to decide without signing in on a team dashboard. |
| **A08 Software or data integrity failures** | Downloaded databases are merged through `Store.merge_from` (never trusted paths: screenshots are copied in or dropped). Archives extract with `filter="data"`. Bundles verify every hash before changing anything. Model replies are parsed into pydantic models, never executed. |
| **A09 Logging and alerting failures** | Model calls stay in the audit log; the run log is redacted; blocked network attempts are reported (offline mode exits 3). A failure is never swallowed silently: `quietly` logs why. |
| **A10 Mishandling of exceptional conditions** | One narrow `try` around the one call that can fail, naming its errors. No catch-all outside `safety/fail_open.py`. A timeout on every request. A step that must not stop a run uses `quietly`; a security decision that fails must **refuse**, not allow. |

## 3. Report

```text
Security gate: 2 findings
  A05  src/tessella/foo.py:42  builds a Jira search from failure text without escaping; use jira._escape
  A10  src/tessella/bar.py:17  `except Exception` around the download; catch httpx.HTTPError
Gate script: clean. bandit: clean. pip-audit: not installed (skipped).
```

Fix every finding before the change goes on; a finding you accept needs a reason written in the
code, not in the chat. Never weaken a check to make a change pass.
