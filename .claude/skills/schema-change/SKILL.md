---
name: schema-change
description: Add or change a table or column in Tessella's SQLite store without breaking existing databases or the merge of CI results. Use whenever a change touches _SCHEMA in memory/store.py, adds stored data, or changes what a stored row means.
---

# Schema change

Tessella's database lives on laptops and in CI caches, and CI databases are merged into local
ones. A schema change that forgets any of the three places below loses data or breaks `merge`.

## The three places (all required)

1. **`_SCHEMA` in `memory/store.py`**: the table or column as a fresh database gets it. A new
   column is nullable or has a default, so old rows stay valid.
2. **`Store._migrate`**: it builds the wanted columns from `_SCHEMA` and adds the missing
   ones to an existing database, leaving it otherwise exactly as it was. Usually nothing to
   write but **check**: open an old database (a copy of `examples/demo_shop/.tessella/tessella.sqlite`
   from before the change) and confirm it still opens and the new column is there.
3. **`memory/merge.py`**: one step per table, with the rules in its docstring: `merge_from`
   adds only what is missing, is **idempotent** (twice is the same as once) and **never
   modifies the other file**. A new table needs a new step; a new column on a merged table
   needs the step to copy it.

Also: derived data (like the vector index) is never merged; it is rebuilt with `reindex`.

## Tests to write

- An old database (create one with the previous schema in the test) opens and gains the column.
- Merging a database that has the new data adds it; merging the same file again adds nothing;
  the other file is unchanged (compare its bytes or a checksum).
- A case or decision written before the change still reads.

## Check before finishing

```bash
venv/bin/pytest -q tests/test_store_threads.py tests/test_backlog.py tests/test_time_value.py
venv/bin/python .claude/skills/pr-quality/measure.py
```

CLAUDE.md's "Time saved" rule applies: a new measured figure must say whether it is Measured,
Calibrated or Assumed.
