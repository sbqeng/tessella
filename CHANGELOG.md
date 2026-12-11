# Changelog

## Unreleased

### Added
- Edit a ticket draft in the review queue before filing: every field and the title, marked as edited, with undo. A later triage keeps a reviewer's words.
- A GitHub Action (`uses: sbqeng/tessella@master`) that runs a real local model on the runner, triages the failures, comments on the pull request and uploads the report.
- `tessella ci --minutes`: a time limit for the model, so a slow runner reports what it did not reach.

- `tessella notify`: a structured email, the PR comment and the CI Summary page, each with direct links to the reports stored on the CI run.

- `tessella review`: download a CI run from GitHub, GitLab, Azure DevOps, Jenkins or CircleCI (or open a downloaded file), merge it and open the queue. Each failure in the email has a Review button.
- `tessella drafts`: one plain page with every ticket draft, published with the run. Each failure in the email and PR comment links to its draft, and filed failures link to their ticket.
- `tessella snapshot`: the database and screenshots as one folder for a CI artifact.
- Decisions are written to `tessella-decisions.jsonl` for you to commit, so CI and teammates know them.
- A rejected failure that returns with new evidence is judged again by the local model, and comes back only if the verdict changes.
- Approving while the board is out of reach is kept and filed when it can be reached.

- Each Open draft link shows only that draft, with buttons to approve, edit, or mark it flaky, already fixed, won't fix, not a bug, a duplicate and more. They open Tessella on your machine to confirm.
- An approval made before a board was set up can be filed later from its panel, and any decision can be taken back.
- Each draft, its failure in the email and the PR comment, and its Jira description link straight to that test in the run's Allure report.
- Each draft has five buttons: Review and file in Jira, Duplicate (showing the matching ticket, or a Jira search), Flaky test, Test or setup problem (files a test-fix task in Jira) and No action needed. The dashboard offers the same choices.
- On the drafts page, Approve opens Jira's Create page filled in, and the other decisions commit a small file through GitHub, so neither needs Tessella running. The dashboard marks a ticket created that way as filed.

### Changed
- Every run keeps its full log, redacted, as JSON lines in `.tessella/logs` (the newest 20 runs); `--verbose` prints every record on stderr.
- Opening the dashboard only reads. Checking Jira for deleted or label-found tickets, filing approvals made while the board was unreachable, and drafting older flaky failures now run in the background every two minutes while the dashboard runs.
- The local database gives each thread its own connection: the dashboard and a running triage read side by side instead of queueing behind one lock; writes still take turns.
- `tessella.yaml` is checked strictly: an unknown or misspelt setting stops the command with one clear message naming the nearest known key (`jira.tokn_env: unknown setting (did you mean token_env?)`), instead of being silently ignored.
- The CI triage has no time limit by default; it runs to the end.
- One screen: the dashboard replaces the review queue. Each failure's panel has the full ticket, screenshots, Edit, an Allure link and one decision control. After a decision the next failure opens.
- A failure with no draft can become a ticket: choose "It is a bug" and fill it in.
- Failure tiles carry colour and a letter, and the page says which folder you are looking at.
- The CI comment is useful with no model: failures are grouped with their kind, how often each failed before, which ones the board already has, and a link to the run.

## 0.1.0 (2026-11-08)

### Added
- Fixer agent for product bugs: reads the code, tries an edit in a temporary copy, keeps it only
  if the failing test passes every re-run and the suite fails nothing new. `tessella fix list`,
  `tessella fix apply` (a new branch, never pushed).
- Jira duplicate search, a board summary for every run, `tessella doctor --board`.
- `tessella ci --comment`: one summary comment on the GitHub PR or GitLab MR.
- Report: three tabs, key numbers, drag-and-drop panels, Board view with decisions.
- Review queue redesign, with the Allure report served and linked.
- Demo shop rebuilt with test personas, a three-step checkout and a 95-test Playwright suite.

### Fixed
- A decision now belongs to one failure, so a test that fails a new way is a new question.
- An approval that filed nothing is judged again once a board is set up.
- Jira tickets are written in wiki markup, so they no longer show literal asterisks and code fences.
- Screenshots are kept next to the store, so rebuilding a report cannot delete them.
- A measured time in an error message no longer makes a flaky failure look new.

### Earlier work

First working version: report readers, clustering, evidence gathering, verdicts on local models,
ticket drafts, review queue, report, offline mode.
