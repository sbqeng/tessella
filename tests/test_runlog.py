"""Each run keeps a redacted JSON-lines log; the console shows warnings unless verbose."""

from __future__ import annotations

import json
import logging

import pytest

from tessella import runlog


@pytest.fixture(autouse=True)
def _clean_handlers():
    """Remove the log handlers a test added, after it."""
    root = logging.getLogger("tessella")
    before = list(root.handlers)
    yield
    for handler in [h for h in root.handlers if h not in before]:
        root.removeHandler(handler)
        handler.close()


def test_a_run_writes_its_records_as_redacted_json_lines(tmp_path):
    """Each command writes its log as JSON lines to its own file, with secrets masked."""
    path = runlog.start("triage", tmp_path)
    logging.getLogger("tessella.test").warning("Authorization: Bearer abc.def.ghi failed")
    entry = json.loads(path.read_text().splitlines()[-1])
    assert path.name.endswith("-triage.jsonl")
    assert entry["level"] == "WARNING" and entry["logger"] == "tessella.test"
    assert "abc.def.ghi" not in entry["message"]


def _fail():
    """Raise an error, so there is a traceback to log."""
    raise ValueError("boom")


def test_a_traceback_is_kept_with_its_record(tmp_path):
    """A logged error keeps its traceback in the record."""
    path = runlog.start("report", tmp_path)
    try:
        _fail()
    except ValueError:
        logging.getLogger("tessella.test").debug("step failed", exc_info=True)
    entry = json.loads(path.read_text().splitlines()[-1])
    assert "ValueError: boom" in entry["error"]


def test_only_the_newest_logs_are_kept(tmp_path):
    """Only the newest run logs are kept; older ones are deleted."""
    for n in range(runlog.KEEP + 5):
        (tmp_path / f"20260101-0000{n:02d}-old.jsonl").write_text("")
    runlog.start("triage", tmp_path)
    assert len(list(tmp_path.glob("*.jsonl"))) == runlog.KEEP


def test_the_console_shows_debug_only_when_verbose(capsys):
    """Debug messages reach the console only with --verbose."""
    runlog.console(verbose=False)
    logging.getLogger("tessella.test").debug("quiet detail")
    runlog.console(verbose=True)
    logging.getLogger("tessella.test").debug("loud detail")
    err = capsys.readouterr().err
    assert "quiet detail" not in err and err.count("loud detail") == 1
