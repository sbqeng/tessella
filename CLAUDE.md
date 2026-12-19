# CLAUDE.md

Guidance for working in this repository. Tessella is the product — a local quality
investigator that triages test failures and drafts bug tickets. The test suites under
`examples/` are fixtures/targets, not the product.

## Environment

- Use the project venv for everything: `venv/bin/python`, `venv/bin/pytest`,
  `venv/bin/pip`. The system Python lacks this project's dependencies.
- Optional features live behind extras in `pyproject.toml`: `llm` (litellm, cloud roles
  only), `queue` (fastapi/uvicorn/jinja2/python-multipart), `vision` (pillow), `html`, `vectors`.
  Install the extra when you touch that feature.
- `tessella init` is the interactive setup path (writes `tessella.yaml`, installs extras,
  starts a project-scoped Ollama server under `.tessella/models/` and pulls models).

## Bug ticket drafts — REQUIRED fields

Every bug ticket draft (`tessella.models.Draft`, produced by `draft/ticket.py`) MUST
populate all of these fields. They render in the dashboard and go into the body filed
to Jira/GitHub on approval. Never ship a draft that silently drops one — fall back to an
explicit `"Not available"` / `"Not determined by the model."` string instead of empty.

1. **Description** — what failed, in one plain sentence.
2. **Steps to reproduce (STR)** — numbered steps. Prefer the recorded flow's HTTP steps;
   otherwise the model's `steps_to_reproduce`; otherwise an explicit "Not available".
3. **Actual result (AR)** — what actually happened.
4. **Expected result (ER)** — what should have happened instead.
5. **Environment** — framework/browser, API vs UI, service/host; from the model, with a
   deterministic fallback derived from the case (`_environment` in `draft/ticket.py`).
6. **Root cause (suspected)** — the model's `root_cause`, as its own field (not merged
   into Description).
7. **Suggested fix** — a short, concrete recommendation for where/how to fix it.
8. **Screenshot(s)** — when the case carries any (`case.screenshots` / evidence images).

These come from the reader model: `verdict/prompts.py` asks for `actual_result`,
`expected_result`, `steps_to_reproduce`, `environment`, `suggested_fix` (in `TicketFields`,
the second call of the two-step verdict, and in `FullVerdict` for one-step) alongside
`root_cause`; `models.Verdict` holds them; `draft/ticket.py` assembles the `Draft` and the
rendered `body`. If you add a required field, update all four plus
the failure panel in `report/template.html` and this list.

## Jira recall and dedup

The pipeline, housekeeping and dashboard reach the board only through `ports.Board`
(`board/adapters.board_for` picks `JiraBoard` or `GitHubBoard`); a new board is a new adapter
there, never an `if settings.board == ...` branch.

Every tessella-filed Jira issue carries a `tessella-<signature>` label. On approval,
`board/jira.create_issue` first searches that label (`find_by_signature`) and links
to an existing match instead of creating a duplicate — so two machines/teammates can't file
the same signature twice. During triage, `board/recall.ticket_gone` asks the board (`Board.exists`)
for each already-filed cluster; if the ticket was deleted (hard 404) it `store.forget`s the
signature so the case re-enters the queue for re-approval. While the dashboard runs,
`queue/housekeeping.py` runs the same check over recent decisions every few minutes, so deleted
tickets drop out of "Recently decided" too. Opening a page only reads: it never calls the board. All these Jira calls fail open:
not configured, no token, or a network/5xx error → behave exactly as the local-only path
(never re-file on doubt, never block offline/CI runs).

Duplicate search (`board/duplicates.py`, `jira.search_text`) lists issues that read like a
new draft as `possible_duplicates`; it never skips, links or files anything, and is skipped
in offline mode.

`tessella ci --comment` (`ci/comment.py`) posts or edits one marked summary
comment on the GitHub PR / GitLab MR, only through `net.client` with the API host in
`network.allow`; it never fails the build and never carries logs, stacks or screenshots.

`board/__init__.py` turns a finished triage into one headline and a status per cluster (already on
the board, probably on the board, new, your call, decided, pending); triage, `--json` and the
CI comment all use it. A near-duplicate is "probably", never "already": only an exact
signature recall with a ticket counts as on the board.

An approval that filed nothing (no board was set up then) does not stand once a board is
configured: `board/recall.filed_nothing` makes triage forget it during triage, the failure is judged afresh and
returns to the queue, and `RunResult.reopened` keeps the old decision so `board/__init__.py` can say so.
Approvals with a ticket skip investigation. A rejection stands, but when the failure comes back with new evidence (`memory/recheck.fingerprint`: re-runs, test source, git diff) and a model is available, it is judged again; it returns to the queue only if the verdict becomes a bug (`Store.reopen`), never for a duplicate rejection. A decision belongs to
one failure (case id + signature): when the same test later fails another way, `open_cases`,
`decided` and `record` treat it as a new question, so an old decision never hides or blocks it.

`tessella forget [SIGNATURE|TICKET]` (`cli/records.py`) is the manual escape hatch: with no argument
it lists recorded decisions; with a signature (full or prefix) or ticket key it calls
`store.forget`, so a stale or no-ticket decision (e.g. one approved before a board was
configured) can be dropped and its failure returned to the queue.

## CI results on a laptop

CI writes to its own SQLite (restored by the CI cache). `tessella snapshot` publishes it with the
screenshots as the `tessella-db` artifact; `tessella review` (`ci/review.py`, `ci/artifacts.py`)
downloads it from GitHub, GitLab, Azure DevOps, Jenkins, CircleCI or a local path and merges it. The
user's run link is the permission for that one download: it must be https and on a known CI service
(`artifacts._KNOWN_HOSTS`) or in `network.allow` (self-hosted servers), only the provider's API host and its known
storage hosts are contacted, and a token only goes to the provider's own hosts. `/review` in the queue
never downloads on a GET. Mail clients open links on their own, so an email only ever opens a page. An email never links to localhost: reading goes to the plain page `tessella drafts` publishes on the run (`ci/drafts_page.py`: no scripts, nothing loaded), deciding is `tessella review`, or `/review` on a team's own `ci.queue_url`. On that page, Approve opens Jira's prefilled Create page (`ci/drafts_page._jira_create`: plain text, the `tessella-<signature>` label; needs `jira.project_id`/`issue_type_id`), other decisions open GitHub's new-file page for one file in `tessella-decisions/` (read by `decisions_file.load`), without Jira set up Approve commits a pending approval the same way (filed by housekeeping while the dashboard runs). The drafts page never links to localhost: only a team's `ci.queue_url` gets `/review?case=&decide=` links, where a GET only shows a confirmation and the POST records it. Housekeeping records a ticket found by its label as filed. CI triage has no time limit unless `minutes` is set.
Decisions are mirrored to `tessella-decisions.jsonl` (`memory/decisions_file.py`): ids, decision, reason
and ticket only, never logs or names. Every `store.forget` also calls `decisions_file.remove`. An
approval while the board is unreachable is `Decision.pending` and is filed by the next housekeeping round.

## Which failures become tickets

`pipeline.py` drafts a ticket for `product_bug`, `test_bug` and `flaky` (flaky drafts are always
written, from the re-run evidence if no model wrote them; housekeeping also drafts older flaky cases). `environment`, `test_data`, and `unknown` are shown for a human decision with no draft. Nothing is
filed without approval. A failure with no verdict yet (e.g.
`tessella triage --no-model`) shows its raw error and no draft; that is expected.

## Reports

The demo suite (`examples/demo_shop`) uses Allure. `run_suite.sh` writes
`reports/allure-results` then generates `reports/allure-report` (carrying history forward
for flaky/trend charts), which `tessella.yaml`'s `inputs.reports` points at. Tessella's
collectors also read Playwright HTML, pytest-html, and JUnit — see `collect/`.

## Time saved

The report's "Time saved" figure is `report/timevalue.py`: net = manual work avoided − review
time. Never invent a baseline or a conversion. Every input must carry its source — Measured
(timestamps in `case_events`/`decisions`), Calibrated (`manual_samples`, written by
`tessella calibrate`) or Assumed (the defaults in `timevalue.ASSUMED`, flagged on the page) —
and a rejected, open or verdict-less cluster earns nothing. Machine time and duplicates avoided
are shown but never turned into hours. `tessella calibrate` must not show the verdict. Schema
changes go through `Store._migrate` so existing databases keep working.

## Outcomes, merge and the report's honesty

- `board/outcomes.py` classifies a Jira resolution as fixed, not a bug or duplicate only for names it
  knows; anything else is `other`. Never guess a resolution into fixed. `tessella sync` and
  `jira.ticket_status` are read-only and fail open (a failed lookup keeps the last outcome).
  The report never calls Jira.
- "Not seen this run" is not "fixed": run comparison cannot tell a fix from tests that were not
  run. Do not label it fixed.
- Probe has no dashboard panel until replay is real. Replay is a stub; never present a planned mutation
  as a finding. Real probe findings come only from imported Schemathesis/ZAP reports
  (`collect/findings.py`): they are Cases with `origin=probe_finding`, skip re-run, test source
  and git diff in `investigate/gather.gather`, and only the checks in `findings.CERTAIN` (or a ZAP alert
  confirmed by a person) are judged without a model.
- `Store.merge_from` must stay idempotent and must not modify the other file. New tables or
  columns go through `_SCHEMA` plus `_migrate`, and into `memory/merge.py` (a step per table).
- Report data embedded for the drawer goes through `_json_for_script` (no raw `<`), and the JS
  builds it with `textContent`, never `innerHTML`. The management view ships no case data.
- The dashboard is the only page the server shows (`/` and `/report`); there is no separate queue
  page. A failure's panel holds the full ticket, edit and one decision control: a list and one button
  (Approve and file, or Submit), never Reject or Delete buttons. It decides only on the live page: it
  POSTs to `/cases/{id}/decide` with `app.state.csrf`, and dragging a Board card asks to confirm. After a
  decision the next failure opens. `/cases/{id}/draft` lets a person make a bug of a failure with no draft,
  with `Not determined by the model.` in what is unknown. A saved report carries no token and is read-only.

## Robustness rules

- A model call that fails (server down, timeout, bad reply) or an investigation step that
  raises marks only that cluster `unknown` with the reason; the run continues
  (`agent.decide`, `verdict/judging.failed`). Never let one cluster abort a triage.
- Re-runs use `Case.test_id` (set by the readers) or an id `investigate/rerun.test_id_for`
  can derive; with none, report "Not re-run". A command that never ran the test is "Could
  not re-run", never "consistent failure".
- Every POST in the review queue checks the per-process form token (`app.state.csrf`).
- The queue serves only the HTML report folders listed in `inputs.reports` (an `index.html`
  inside), at `/reports/<n>/` on its own port (the dashboard's plus one, `create_reports_app`),
  behind the same sign-in; nothing else on disk. Never serve reports from the dashboard's port: a
  report's HTML would then share the dashboard's origin and could read its form token.
- `safety/net.is_allowed` treats `localhost`, `127.0.0.1` and `::1` as one host (same port).

## Local models first

- Local roles are called by `llm/local.py` through `net.client`; never route a
  local role through LiteLLM. LiteLLM is only for roles the user configured as cloud.
- Structured replies go through `llm.complete_json` with a pydantic model. Reply schemas use
  `Literal`/plain types (no `$defs`) so every local server can enforce them.
- Every evidence item keeps its index in the pack (`verdict/pack.py`): verdicts cite by index.
- Tests never call a model: replace `llm._ask_model(ms, messages, **kw)`. `tests/conftest.py` gives
  each test its own reply cache.

## Memory and eval

- Similarity recall only adds evidence (`EvidenceKind.memory`) and possible duplicates; it
  never skips investigation. Only an exact signature match skips it (`memory/recall.py`).
- Embeddings go through `llm.embed` (policy check and audit) with the `embedder` role. The
  vector index is derived data: never put it in `tessella merge`, rebuild with `reindex`.
  Vectors from different embedder models are never compared.
- Few-shot examples are calibration, not evidence: they carry no numbers and must not be
  citable.
- `tessella eval` never writes to the store, never uses memory or few-shot examples, and
  skips the reply cache unless `--cache`. Gather evidence once per cluster, judge copies.
- Tests replace `llm._embed_texts(ms, texts, allow)` as they replace `llm._ask_model`.

## Investigation

- Logs are read from the test's own start/end (`Case.started_at`/`failed_at`, set by the
  Allure and JUnit readers) as naive local time. Only errors, warnings, failed requests and
  lines naming the failure's endpoints are kept, all redacted.
- The investigator's tools (`investigate/tools.py`) are plain code; only offer a tool that
  can work for the case. Re-runs, including the detailed re-run and fixer checks, hold
  `tools._RERUN_LOCK` or run in the sequential part of triage; never two at once.
- A fixer patch is applied only in a temporary copy (`draft/patch.verify`), never to the
  user's files, and kept only if the test passes on every re-run.
- The fixer agent (`draft/fixer_agent.py`, product bugs) follows the same rule: its tools are
  plain code confined to the repository (no SKIP dirs, never test files), each patch is tried
  in a `Sandbox` copy with the app started from it (`fix.app_command`), and it is kept only if
  the failing test passes every re-run and `fix.suite_command` fails no test the unpatched
  copy did not. `tessella fix apply` is the only path to the user's files: a new branch, one
  commit, refused with uncommitted changes, never pushed.
- `investigate/gather.keep_screenshots` copies a case's images under the store's folder when it is
  saved: report paths go stale when the report is rebuilt.
- Screenshots leave the machine only through `safety/redact_image.for_upload` in the queue's
  approve path.

## Offline, containers and team

- Offline mode (`safety/egress.py`) is an audit hook that cannot be removed; `disable()` only makes
  it a no-op. Tests that turn it on must turn it off (see the `offline` fixture in
  `tests/test_ship.py`). Code that catches exceptions broadly still leaves the attempt in
  `egress.attempts`, which is what `triage` reports and exits 3 on.
- `bundle.py` is copied into every bundle as `install.py`: keep it to the standard library
  (it reads Tessella's version from package metadata at build time). Install must verify every
  hash before it changes anything.
- The image installs from `requirements.lock` with `--require-hashes`; after changing
  dependencies in `pyproject.toml`, regenerate it (command at the top of the file).
- The queue never listens beyond loopback without `team.reviewers` (except `--no-sign-in`,
  for a container published to 127.0.0.1 only). With reviewers, `Decision.by` is the
  signed-in name, never the form field. Reviewer passwords and model API keys are env var
  names in the config, never values.
- Models live in the repository: the project-scoped Ollama (`ollama.enabled`, on by
  default, port 11435, `.tessella/models` found upward by `llm/ollama.project_root`).
  Only commands that call a model start it (`cli.common.settings(..., models=True)`); tests never do
  (`conftest._no_model_server`). Default model everywhere: qwen3.5.
- `tessella mcp` is read-only: never add a tool that approves, rejects, files or edits.

## Code quality (REQUIRED, checked on every change)

Code is read far more often than it is written. Every change must leave the code readable for a
person new to it, easy to extend, and no bigger than the task needs. These are requirements, not
preferences. Before committing or opening/updating a pull request, run the `pr-quality` skill
(`.claude/skills/pr-quality`): `measure.py` must report no finding in any file the change touches
(the whole file, not only the changed lines), and the judged score must be 11/12 or better.
`measure.py --all` shows the state of the whole repository.

- **SOLID.** One reason to change per function, class and module (a function that parses,
  decides and prints is three functions). Extend through the existing seams (`READER` in
  `collect/`, `ORACLES` in `probe/oracles.py`, roles in `llm/__init__.py`, `board/adapters.py`)
  instead of adding `if kind == ...` branches. Depend on small interfaces and pass collaborators
  in; don't reach into another module's private names (`_name`) from outside it.
- **DRY.** Before writing a helper, search for one (`grep -rn`); reuse or extend it. The same
  logic in two places is one function. Repeated literals (paths, messages, magic numbers)
  become one named constant. Don't copy a block and edit it: factor out what differs.
- **YAGNI.** Build only what the task asks for now. No options, parameters, flags, branches,
  config keys or abstractions "for later"; no dead code, no commented-out code, no unused
  arguments. Delete what a change makes unused, in the same change.
- **KISS: flat, short functions.** Hard limits, all measured:
  - a function is at most 40 lines and 30 statements, with at most 5 parameters;
  - complexity (branches and loops) at most 8, nesting at most 3 blocks deep;
  - **no loop inside another loop in one function**: the inner loop becomes a named function
    (or a comprehension) that says what it finds;
  - **no if/elif chain of three or more branches that compare one thing with fixed values**: a
    lookup table (a dict of name to function) replaces it (`measure.py` reports it as CHAIN);
  - **no `except` that only passes**: say why with `contextlib.suppress(<the error>)`, or handle it
    (SILENT);
  - early returns instead of nested `if`s; no clever one-liners where two plain lines read better.
- **Errors: one try, narrow, specific.** At most one `try` per function, around only the call that
  can fail, catching only the errors that call can raise (`OSError`, `httpx.HTTPError`,
  `ValueError`...). Never a catch-all `except Exception` in feature code: where a step must
  never stop a run ("fail open": logs, history, duplicate search, board checks), call
  `safety.fail_open.quietly(...)`, the one place that catches everything and logs why.
  Otherwise let the error rise to where something can be done about it.
- **Names and docstrings (as important as the code).** Names are plain English words that say
  what a thing is or does: `model`, not `ms`; `record_for_eval`, not `_record`; no initials,
  no abbreviations, no generic `data`/`handle`/`process`/`_call`. Every module, class and
  function, private ones and tests included, has a docstring in plain English that a person
  new to the code understands without reading the body: what it is for, what it returns, and
  why when that is not obvious. For a test: what behaviour it proves. One line is enough for a
  small helper.
- **Imports at the top of the module**, grouped stdlib, third-party, first-party, in tests too.
  No import statement inside a function, ever: not to save time, not to dodge an import cycle
  (fix the cycle instead). A package from an optional extra that may not be installed (litellm,
  pillow, pytesseract, mcp, the dashboard's fastapi) is loaded through `tessella.extras`
  (`extras.pillow()`, `extras.litellm()`...), which names the pip command when it is missing;
  a new extra gets its loader there. Tests import the dev extra's packages at the top.
- **No spaghetti.** Data flows one way through clear steps; no hidden state, no flags that
  change what a function means, no functions that do something different depending on who
  calls them.
- **Existing code:** when you touch a file, bring the whole file to these rules in the same
  change; don't rewrite unrelated files.

## Conventions

- **Never edit `tessella.yaml` (any location, including `examples/**/tessella.yaml`).**
  It is the user's own config and may hold references to their real credentials. Change
  the schema/defaults in `config.py` and the documented template in `tessella.example.yaml`
  instead; when the user needs a config change, tell them what to edit and let them do it.
- Keep integrations as small single-purpose modules (`board/`, `llm/` and `ci/`).
- Secrets never go in `tessella.yaml` — only the name of an env var to read
  (`jira.token_env`, `github.token_env`). See the `token` properties in `config.py`.
- Run `venv/bin/pytest` before calling a change done.

## Skills (`.claude/skills/`)

Each skill is a checklist, with a script where a check can be mechanical. Run the ones that match
the work, in this order of habit:

| When | Skill |
|---|---|
| Changing code | `schema-change`, `ticket-field`, `new-integration`, `deps-update`, `planned-markers`, `config-hands-off` |
| Before every commit | `pr-quality` (scale and `measure.py`), `plain-english-review`, `coverage-sweep` |
| Before every push | `pre-push` (runs the tests, quality, `security-gate`, bandit, pip-audit and the guard rails) |
| Reviewing a PR | `pr-self-review`, with `security-audit` for a deep security review |
| After a change to a product flow | `demo-cycle`, `ticket-draft-check`, `jira-dedup-check`, `ci-flow-check`, `dashboard-check`, `eval-check` |
| Now and then | `architecture-map`, `readme-and-assets` |

`security-gate` follows the OWASP Top 10:2025. The measured rules live in
`.claude/skills/pr-quality/measure.py`; CI runs it (the `quality` job), and Claude reviews every
pull request (`code-review.yml`) against this file.
