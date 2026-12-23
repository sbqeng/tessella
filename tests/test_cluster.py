"""Clustering: failures that fail the same way share a signature."""

from pathlib import Path

from tessella.cluster.signature import cluster, normalize, top_project_frame
from tessella.collect.junit import READER as JUNIT
from tessella.models import Case, Origin

FIXTURES = Path(__file__).parent / "fixtures"


def test_normalize_removes_ids_and_numbers():
    """Two messages that differ only in ids and numbers become the same text."""
    a = normalize("expected status 200, got 500 for order 8812")
    b = normalize("expected status 200, got 500 for order 9931")
    assert a == b


def test_same_problem_different_data_is_one_cluster():
    """Failures with the same problem and different data form one group."""
    cases = JUNIT.read(FIXTURES / "junit_sample.xml", [])
    groups = cluster(cases)
    assert len(groups) == 2  # two cancel-order failures + one login timeout
    assert sorted(len(m) for m in groups.values()) == [1, 2]


def _pytest_failure(name: str, message: str, where: str) -> Case:
    """A failure as pytest's own traceback reports it, ending at `where` (file:line)."""
    stack = (f"    def {name}():\n>       assert result == expected\nE       {message}\n\n"
             f"{where}: AssertionError")
    return Case(id=name, origin=Origin.test_failure, title=name, message=message, stack=stack)


def test_pytest_tracebacks_keep_unrelated_failures_apart():
    """pytest's traceback names the failing line as `tests/x.py:25: ...`. Two different tests whose
    messages only differ in numbers must not become one cluster (on the demo shop a UI search
    test and an API status test did, and shared one verdict), while the parametrized runs of one
    test, failing on the same line, still do."""
    search = _pytest_failure("test_search", "AssertionError: assert 6 == 1", "tests/ui/test_inventory.py:58")
    status = _pytest_failure("test_status", "AssertionError: assert 500 == 404", "tests/api/test_orders_api.py:103")
    runs = [_pytest_failure(f"test_code[{n}]", f"AssertionError: assert '{code}' == 'TILE25'",
                            "tests/api/test_orders_api.py:25") for n, code in enumerate(("tile25", "Tile25"))]
    assert top_project_frame(search.stack) == "test_inventory.py:58"
    groups = cluster([search, status, *runs])
    assert sorted(len(members) for members in groups.values()) == [1, 1, 2]
