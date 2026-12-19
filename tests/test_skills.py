"""The checking scripts that ship with the repository's skills: each one must find what it
promises to find, and must stay quiet on clean code."""

import importlib.util
import json
import sqlite3
from pathlib import Path

SKILLS = Path(__file__).parent.parent / ".claude" / "skills"


def _script(skill: str, name: str):
    """A skill's script loaded as a module (the skills folder is not an importable package)."""
    spec = importlib.util.spec_from_file_location(name, SKILLS / skill / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


measure = _script("pr-quality", "measure")
gate = _script("security-gate", "gate")
check_drafts = _script("ticket-draft-check", "check_drafts")
planned = _script("planned-markers", "planned")
candidates = _script("plain-english-review", "candidates")
architecture = _script("architecture-map", "map")
pre_push = _script("pre-push", "pre_push")


def _write(tmp_path, text: str, name: str = "sample.py") -> str:
    """A Python file with the given source in the test's folder; its path."""
    path = tmp_path / name
    path.write_text(text)
    return str(path)


def _codes(findings: list[str]) -> set[str]:
    """The finding codes (the second word of each line) in a list of finding lines."""
    return {line.split()[1] for line in findings}


def test_measure_flags_a_chain_of_name_checks_but_not_a_short_or_mixed_one(tmp_path):
    """Three or more branches comparing one name with fixed values should be a table; two
    branches, or branches testing different things, are fine."""
    chain = '"""m"""\n\n\ndef pick(kind):\n    """p"""\n    if kind == "a":\n        return 1\n    elif kind in ("b", "c"):\n        return 2\n    elif kind == "d":\n        return 3\n    return 0\n'
    short = '"""m"""\n\n\ndef pick(kind):\n    """p"""\n    if kind == "a":\n        return 1\n    elif kind == "b":\n        return 2\n    return 0\n'
    mixed = '"""m"""\n\n\ndef pick(kind, size):\n    """p"""\n    if kind == "a":\n        return 1\n    elif size == "b":\n        return 2\n    elif kind == "d":\n        return 3\n    return 0\n'
    assert _codes(measure.shape_findings(_write(tmp_path, chain))) == {"CHAIN"}
    assert measure.shape_findings(_write(tmp_path, short)) == []
    assert measure.shape_findings(_write(tmp_path, mixed)) == []


def test_measure_flags_silent_and_catch_all_excepts_even_inside_a_tuple(tmp_path):
    """An except that only passes, and one that names Exception among other errors, are both
    flagged; a narrow except that does something is not."""
    bad = '"""m"""\n\n\ndef quiet():\n    """q"""\n    try:\n        run()\n    except (ValueError, Exception):\n        pass\n'
    good = '"""m"""\n\n\ndef loud():\n    """l"""\n    try:\n        run()\n    except ValueError:\n        return None\n'
    assert _codes(measure.shape_findings(_write(tmp_path, bad))) == {"CATCH", "SILENT"}
    assert measure.shape_findings(_write(tmp_path, good)) == []


def test_measure_flags_imports_hidden_in_calls(tmp_path):
    """`__import__(...)` is an import inside code and is flagged like any other."""
    source = '"""m"""\n\n\ndef late():\n    """l"""\n    return __import__("re")\n'
    assert _codes(measure.shape_findings(_write(tmp_path, source))) == {"IMPORT"}


def test_security_gate_finds_each_dangerous_pattern_and_honours_an_explained_exception(tmp_path):
    """A shell call, an unchecked request and a weak hash are found; the same line with a
    `gate: ok` reason is accepted, and a pattern in a comment is not a finding."""
    source = ("import subprocess, httpx, hashlib\n"
              "subprocess.run(cmd, shell=True)\n"
              "httpx.get(url)\n"
              "hashlib.sha1(b'x')\n"
              "# shell=True in a comment\n"
              "subprocess.run(cmd, shell=True)  # gate: ok - the user's own command\n")
    found = gate.findings_in(_write(tmp_path, source))
    assert [line.split()[0].split(":")[-1] for line in found] == ["2", "3", "4"]


def _database_with(tmp_path, cases: list[dict]) -> Path:
    """A Tessella database holding one triage run and these cases."""
    path = tmp_path / ".tessella" / "tessella.sqlite"
    path.parent.mkdir()
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE runs (at TEXT)")
    db.execute("CREATE TABLE cases (payload TEXT, created_at TEXT)")
    db.execute("INSERT INTO runs VALUES ('2026-12-18T10:00:00')")
    for case in cases:
        db.execute("INSERT INTO cases VALUES (?, '2026-12-18T10:00:01')", (json.dumps(case),))
    db.commit()
    db.close()
    return path


def _draft(**overrides) -> dict:
    """A complete draft, with the given fields changed."""
    fields = {name: "text" for name in check_drafts.REQUIRED} | {"images": []}
    return fields | overrides


def test_draft_check_reports_missing_fields_images_and_merged_clusters(tmp_path):
    """A draft with an empty field or a missing image is a problem; a cluster joining tests of
    different files is a problem; a give-up text is only a note."""
    cases = [
        {"title": "a.test#one", "signature": "s1", "verdict": {"category": "product_bug"},
         "draft": _draft(steps_to_reproduce="", images=["gone.png"])},
        {"title": "b.test#two", "signature": "s1", "verdict": {"category": "test_bug"},
         "draft": _draft(suggested_fix="Not determined by the model.")},
    ]
    stored = check_drafts.latest_cases(_database_with(tmp_path, cases))
    problems = check_drafts.draft_problems(stored[0], tmp_path)
    assert "steps_to_reproduce is empty" in problems and "screenshot missing on disk: gone.png" in problems
    assert check_drafts.draft_problems(stored[1], tmp_path) == []
    assert check_drafts.draft_notes(stored[1]) == ["suggested_fix says 'Not determined by the model.'"]
    assert len(check_drafts.merged_problems(stored)) == 1


def test_planned_scan_accepts_marked_stubs_and_flags_unmarked_ones(tmp_path):
    """A function that raises NotImplementedError needs a PLANNED or TODO marker, in its own text
    or in the module docstring."""
    unmarked = _write(tmp_path, '"""m"""\n\n\ndef later():\n    """l"""\n    raise NotImplementedError\n', "a.py")
    marked = _write(tmp_path, '"""m. PLANNED."""\n\n\ndef later():\n    """l"""\n    raise NotImplementedError\n', "b.py")
    assert len(planned.unmarked_stubs(unmarked)) == 1
    assert planned.unmarked_stubs(marked) == []


def test_naming_candidates_list_abbreviations_short_names_and_thin_docstrings(tmp_path):
    """The review list names an abbreviation, a generic word, a one-letter parameter and a docstring that only repeats the name."""
    source = '"""m"""\n\n\ndef handle_ms(q):\n    """handle ms"""\n    return q\n'
    reasons = " | ".join(candidates.file_candidates(_write(tmp_path, source)))
    assert "'ms' is an abbreviation" in reasons and "'handle' says nothing" in reasons
    assert "parameter `q`" in reasons and "only repeats the name" in reasons


def test_architecture_map_finds_loops_and_draws_every_dependency():
    """A loop between packages is reported with its path, and each dependency becomes an arrow."""
    graph = {"a": {"b"}, "b": {"a"}, "c": set()}
    assert architecture.loop_in(graph) in ("a -> b -> a", "b -> a -> b")
    assert architecture.loop_in({"a": {"b"}, "b": set()}) is None
    assert "a --> b" in architecture.mermaid({"a": {"b"}, "b": set()})


def test_pre_push_guards_catch_a_personal_email_a_defect_hint_and_a_localhost_link():
    """The guard patterns match what they exist to stop, and let ordinary text through."""
    personal = "contact me at someone@" + "gmail.com"  # built in two parts so this file is not itself a hit
    assert pre_push.PRIVATE_EMAIL.search(personal)
    assert not pre_push.PRIVATE_EMAIL.search("12345+name@users.noreply.github.com")
    assert pre_push.DEFECT_HINTS.search("# this is a planted bug") and not pre_push.DEFECT_HINTS.search("# totals the cart")
    assert pre_push.LOCALHOST_LINK.search('href="http://127.0.0.1:8484/review"')
    assert not pre_push.LOCALHOST_LINK.search("https://github.com/o/r")
