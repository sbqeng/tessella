"""The report readers: JUnit, Allure, Playwright, pytest-html, traces and HAR."""

import json
from pathlib import Path

from tessella.collect import collect_cases, collect_flows
from tessella.collect.allure import READER as ALLURE
from tessella.collect.junit import READER as JUNIT

FIXTURES = Path(__file__).parent / "fixtures"


def test_junit_reads_only_failures():
    """The JUnit reader turns only failed tests into failures, with the test's name and message."""
    cases = JUNIT.read(FIXTURES / "junit_sample.xml", [])
    assert len(cases) == 3
    assert cases[0].title == "tests.test_orders::test_cancel_order_1"
    assert "500" in cases[0].message


def test_dispatch_picks_junit_reader():
    """Collecting a JUnit file picks the JUnit reader by itself."""
    cases = collect_cases([str(FIXTURES / "junit_sample.xml")], [])
    assert len(cases) == 3


def test_allure_generated_report(tmp_path):
    """A generated Allure report is recognised, and only its failed tests become failures."""
    tc = tmp_path / "data" / "test-cases"
    tc.mkdir(parents=True)
    (tc / "a.json").write_text(json.dumps({
        "name": "checkout", "fullName": "shop.CheckoutTest.checkout", "status": "failed",
        "statusDetails": {"message": "Expected total 10.00 but was 9.99", "trace": "at Checkout.java:31"},
    }))
    (tc / "b.json").write_text(json.dumps({"name": "ok", "status": "passed"}))
    assert ALLURE.can_read(tmp_path)
    cases = ALLURE.read(tmp_path, [])
    assert [c.title for c in cases] == ["shop.CheckoutTest.checkout"]


def test_allure_keeps_each_parametrized_run_apart(tmp_path):
    """Allure's fullName leaves out pytest parameters, so two failing runs of one parametrized
    test must still become two failures, each titled with its parameters, with their own ids
    and re-run ids (on the demo shop one silently replaced the other)."""
    tc = tmp_path / "data" / "test-cases"
    tc.mkdir(parents=True)
    for n, key in enumerate(("lohi", "hilo")):
        (tc / f"{n}.json").write_text(json.dumps({
            "name": f"test_sort[{key}]", "fullName": "tests.test_shop#test_sort", "status": "failed",
            "labels": [{"name": "framework", "value": "pytest"}, {"name": "package", "value": "tests.test_shop"}]}))
    cases = ALLURE.read(tmp_path, [])
    assert [c.title for c in cases] == ["tests.test_shop#test_sort[lohi]", "tests.test_shop#test_sort[hilo]"]
    assert len({c.id for c in cases}) == 2
    assert [c.test_id for c in cases] == ["tests/test_shop.py::test_sort[lohi]", "tests/test_shop.py::test_sort[hilo]"]


def test_har_becomes_flow_and_skips_assets(tmp_path):
    """A HAR recording becomes a flow of API steps, without images and other assets, and with secret
    headers masked."""
    har = {"log": {"entries": [
        {"request": {"method": "POST", "url": "https://shop.local/api/orders", "headers": [
            {"name": "Authorization", "value": "Bearer abc"}], "postData": {"text": "{\"qty\": 1}"}},
         "response": {"status": 201, "content": {"mimeType": "application/json",
                                                 "text": "{\"id\": \"ord_8812abcd\"}"}}},
        {"request": {"method": "GET", "url": "https://shop.local/logo.png", "headers": []},
         "response": {"status": 200, "content": {"mimeType": "image/png"}}},
    ]}}
    p = tmp_path / "checkout.har"
    p.write_text(json.dumps(har))
    flows = collect_flows([str(p)], ["Authorization"])
    assert len(flows) == 1 and len(flows[0].steps) == 1
    assert flows[0].steps[0].headers["Authorization"] == "[REDACTED]"
