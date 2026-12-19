---
name: demo-cycle
description: Run Tessella end to end on the demo shop (run the suite, run triage with the local model, audit the result), find the gaps, fix them with tests, and run again until clean. Use after a change to triage, clustering, collectors, drafting, the store or the queue, when asked to "run the full cycle" or to check that the product still works for real.
---

# Demo cycle

Reading code does not show that the product works. This skill runs the real thing, on the demo
shop, and checks what comes out. Four rounds of this found three real bugs in one afternoon
(a crash on a cluster, parametrized runs overwriting each other, unrelated failures merged).

## Rules first

- Never edit any `tessella.yaml`. If the run needs a different setting, say which line to change.
- The demo shop's answer key lives outside the repository. Never add hints about its defects to
  the repository, to a test, or to a commit message.
- The suite and the model take minutes: run them in the background and wait for the
  notification. Do not poll.

## One round

1. **Save the demo database** so the round can be undone:
   `cp examples/demo_shop/.tessella/tessella.sqlite <scratch folder>/demo-before.sqlite`
2. **Run the suite** (writes the Allure report Tessella reads):
   `cd examples/demo_shop && PATH=../../venv/bin:$PATH bash run_suite.sh -q`
   About 4 minutes. Note how many tests failed.
3. **Run triage** with the local model (also minutes):
   `cd examples/demo_shop && ../../venv/bin/tessella triage`
4. **Audit the result:**
   - `venv/bin/python .claude/skills/ticket-draft-check/check_drafts.py` (every draft complete,
     screenshots on disk, no unrelated failures merged).
   - The number of failures in the triage header equals the number of failed tests in step 2
     (a lower number means failures were lost or merged).
   - Open the dashboard with the `dashboard-check` skill: pages load, links work.
   - Read three verdicts. Does each root cause match its failure? A model that explains the
     wrong test means the evidence was wrong.
5. **For every gap:** find the cause in the code, fix it, and write a test that fails without the
   fix (check this by stashing the fix once). Never fix only the symptom in the demo data.
6. **Run the round again** from step 2 (or from step 3 if only triage code changed) until the
   audit is clean and nothing crashes.

## Reporting

Say, per round: what was run, what was wrong, what you fixed, which test now covers it. Finish
with the clean run's numbers (failures, clusters, drafts).
