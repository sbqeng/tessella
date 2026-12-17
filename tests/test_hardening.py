"""Phase 0 hardening: loopback allowlist, re-run ids, queue form token, model failures,
and the `doctor --models` checks."""

import json
import sys

import httpx
import pytest
import respx
from starlette.testclient import TestClient

from tessella import llm, pipeline
from tessella.ci import artifacts as ci_artifacts
from tessella.collect.allure import READER as ALLURE
from tessella.config import ModelSettings, Settings
from tessella.investigate import rerun
from tessella.llm import health as model_health
from tessella.memory.store import Store
from tessella.models import Case, Category, Draft, DraftKind, Evidence, EvidenceKind, Origin, Verdict
from tessella.pipeline import triage
from tessella.queue.app import answer_only_to_this_machine, create_app
from tessella.safety import fail_open, net, redact_image
from tessella.verdict import agent


def _case(title="tests/test_pay.py::test_pay", test_id=""):
    """A failure with report evidence, titled like a pytest node id."""
    return Case(id="c1", origin=Origin.test_failure, title=title, test_id=test_id,
                message="boom", evidence=[Evidence(kind=EvidenceKind.report, summary="failed")])


# --- loopback allowlist ---------------------------------------------------------------

def test_loopback_spellings_are_one_host():
    """localhost, 127.0.0.1 and ::1 are one host for network.allow, but the port must still match
    and other hosts are not covered."""
    assert net.is_allowed("http://127.0.0.1:11435", ["localhost:11435"])
    assert net.is_allowed("http://localhost:11435", ["127.0.0.1:11435"])
    assert net.is_allowed("http://[::1]:11435", ["localhost:11435"])
    assert not net.is_allowed("http://127.0.0.1:9999", ["localhost:11435"])  # port still counts
    assert not net.is_allowed("http://example.com:11435", ["localhost:11435"])


def test_init_style_config_lets_the_reader_through(tmp_path):
    """The config `tessella init` writes (server at 127.0.0.1, allowlist entry for localhost) lets
    the reader through the policy check."""
    s = Settings.model_validate({
        "models": {"reader": {"provider": "ollama_chat", "name": "m",
                              "base_url": "http://127.0.0.1:11435"}},
        "network": {"allow": ["localhost:11435"]},
    })
    s.data_policy.audit_log = str(tmp_path / "calls.jsonl")
    assert llm.authorize_call("reader", s, []).name == "m"


# --- re-run ids -----------------------------------------------------------------------

def test_reader_id_wins_and_path_titles_are_used_as_is(tmp_path):
    """The test id the report reader set is used to re-run the test; titles that are already a path
    and test name are used as they are."""
    assert rerun.test_id_for(_case(test_id="tests/a.py::t[chromium]")) == "tests/a.py::t[chromium]"
    assert rerun.test_id_for(_case("tests/a.py::t")) == "tests/a.py::t"
    assert rerun.test_id_for(_case("e2e/cart.spec.ts:12")) == "e2e/cart.spec.ts:12"


def test_junit_dotted_title_maps_to_the_file_and_class(tmp_path):
    """A JUnit title with dots is turned into the test file, class and test that pytest can run."""
    (tmp_path / "tests" / "api").mkdir(parents=True)
    (tmp_path / "tests" / "api" / "test_orders.py").write_text("")
    case = _case("tests.api.test_orders.TestCancel::test_refund")
    assert rerun.test_id_for(case, tmp_path) == "tests/api/test_orders.py::TestCancel::test_refund"


def test_title_with_no_runnable_id_is_not_rerun():
    """A title with no id a test runner understands is reported as not re-run, never as a consistent
    failure."""
    ev = rerun.rerun(_case("Checkout > pays with a card"), "pytest {test_id} -q")
    assert ev.summary.startswith("Not re-run") and "consistent" not in ev.summary


def test_command_that_never_ran_the_test_is_not_a_consistent_failure(tmp_path):
    """A re-run whose command could not start, failed with a usage error, or ran no tests is
    reported as could not re-run, never as a consistent failure."""
    missing = rerun.rerun(_case(), "no-such-binary-xyz {test_id}", attempts=1)
    assert missing.summary.startswith("Could not re-run") and "could not start" in missing.summary
    fake = tmp_path / "pytest"  # exit code 4 = usage error, e.g. a node id that doesn't exist
    fake.write_text("#!/bin/sh\nexit 4\n")
    fake.chmod(0o755)
    usage = rerun.rerun(_case(), f"{fake} {{test_id}}", attempts=2)
    assert usage.summary == "Could not re-run: exit 4, the test did not run"
    says_so = f"{sys.executable} -c \"print('no tests ran'); raise SystemExit(1)\""
    nothing = rerun.rerun(_case(), says_so, attempts=1)
    assert nothing.summary.startswith("Could not re-run")


def test_real_failures_and_passes_still_count():
    """A re-run that really fails or really passes every time is reported as such."""
    fail = rerun.rerun(_case(), f"{sys.executable} -c 'raise SystemExit(1)'", attempts=2)
    ok = rerun.rerun(_case(), f"{sys.executable} -c 'pass'", attempts=2)
    assert fail.summary.startswith("Failed on all 2") and ok.summary.startswith("Passed on all 2")


def test_allure_pytest_result_carries_a_node_id(tmp_path):
    """A pytest result in an Allure report gets the pytest node id, so it can be re-run."""
    folder = tmp_path / "data" / "test-cases"
    folder.mkdir(parents=True)
    (folder / "x.json").write_text(json.dumps({
        "name": "test_cancel[chromium]", "fullName": "tests.ui.test_shop#test_cancel",
        "status": "failed", "statusMessage": "boom",
        "labels": [{"name": "framework", "value": "pytest"},
                   {"name": "package", "value": "tests.ui.test_shop"}]}))
    [case] = ALLURE.read(tmp_path, [])
    assert case.test_id == "tests/ui/test_shop.py::test_cancel[chromium]"


# --- queue form token -----------------------------------------------------------------

def test_queue_refuses_a_decision_without_its_form_token(tmp_path):
    """The dashboard refuses a decision without its form token and records nothing; with the token
    the decision is recorded."""
    s = Settings()
    s.storage.path = str(tmp_path / "t.sqlite")
    Store(s.storage.path).save_case(_case())
    app = create_app(s)
    client = TestClient(app)
    assert app.state.csrf in client.get("/").text
    forged = client.post("/cases/c1/decide", data={"action": "approve"}, follow_redirects=False)
    assert forged.status_code == 403
    assert not Store(s.storage.path).decided("c1")
    form = {"action": "reject", "reason": "flaky", "csrf": app.state.csrf}
    real = client.post("/cases/c1/decide", data=form,
                       follow_redirects=False)
    assert real.status_code == 303 and Store(s.storage.path).decided("c1")


# --- model failures -------------------------------------------------------------------

def _boom(ms, messages, **_):
    """Stand in for a model server that refuses the connection."""
    raise httpx.ConnectError("connection refused")


def test_model_server_down_gives_unknown_not_a_crash(tmp_path, monkeypatch):
    """When the model server cannot be reached, the verdict is unknown with the error as the reason,
    instead of a crash."""
    s = Settings()
    s.data_policy.audit_log = str(tmp_path / "calls.jsonl")
    monkeypatch.setattr(llm, "_ask_model", _boom)
    v = agent.decide(_case(), s)
    assert v.category == Category.unknown and "ConnectError" in v.root_cause


def test_one_failing_cluster_does_not_stop_the_run(tmp_path, monkeypatch):
    """When investigating one group raises an error, that group is marked unknown with the error,
    and the other groups are still investigated."""
    report = tmp_path / "junit.xml"
    report.write_text(
        '<testsuite><testcase classname="a" name="t1"><failure message="one"/></testcase>'
        '<testcase classname="b" name="t2"><failure message="two"/></testcase></testsuite>')
    s = Settings()
    s.inputs.reports = [str(report)]
    s.storage.path = str(tmp_path / "t.sqlite")
    s.data_policy.audit_log = str(tmp_path / "calls.jsonl")
    calls = []

    def flaky_heuristic(case):
        """Raise on the first cluster, judge the rest as flaky."""
        calls.append(case.title)
        if len(calls) == 1:
            raise RuntimeError("investigation blew up")

    monkeypatch.setattr(agent, "heuristic", flaky_heuristic)
    result = triage(s, rerun=False, use_model=False)
    verdicts = [m[0].verdict for m in result.clusters.values()]
    assert len(calls) == 2  # the second cluster was still investigated
    assert verdicts[0].category == Category.unknown and "RuntimeError" in verdicts[0].root_cause


def _junit(tmp_path, *failures: tuple[str, str]) -> Settings:
    """Settings reading a JUnit report with one failing test per (name, message), with the store
    and audit log in the test's folder."""
    cases = "".join(f'<testcase classname="c" name="{name}"><failure message="{message}"/></testcase>'
                    for name, message in failures)
    report = tmp_path / "junit.xml"
    report.write_text(f"<testsuite>{cases}</testsuite>")
    s = Settings()
    s.inputs.reports = [str(report)]
    s.storage.path = str(tmp_path / "t.sqlite")
    s.data_policy.audit_log = str(tmp_path / "calls.jsonl")
    return s


def test_a_verdict_citing_evidence_other_tests_lack_still_drafts_every_test(tmp_path, monkeypatch):
    """Only a cluster's lead is investigated, so its verdict cites the lead's evidence numbers.
    The other tests of the cluster still get a draft, cite nothing, and the run finishes (this
    crashed a demo shop triage with an IndexError)."""
    s = _junit(tmp_path, ("t1", "total is wrong"), ("t2", "total is wrong"))

    def bug_citing_far_evidence(case):
        """A product bug citing evidence number 7, beyond what any of these cases holds."""
        return Verdict(category=Category.product_bug, confidence=0.9, root_cause="rc", evidence_used=[0, 7])

    monkeypatch.setattr(agent, "heuristic", bug_citing_far_evidence)
    [members] = triage(s, rerun=False, use_model=False).clusters.values()
    lead, other = members
    assert lead.verdict.evidence_used == [0, 7] and other.verdict.evidence_used == []
    assert lead.draft and other.draft and lead.cited_evidence() == lead.evidence[:1]


def test_a_cluster_whose_draft_fails_is_unknown_and_the_run_goes_on(tmp_path, monkeypatch):
    """When writing one cluster's draft raises, that cluster is saved as unknown with the reason
    and no draft, and the next cluster is still drafted."""
    s = _junit(tmp_path, ("t1", "one"), ("t2", "two"))
    monkeypatch.setattr(agent, "heuristic", lambda case: Verdict(category=Category.product_bug, confidence=0.9, root_cause="rc"))
    drafted = []

    def ticket_failing_once(case, duplicates=None):
        """Raise for the first cluster's draft, draft the rest as usual."""
        drafted.append(case.title)
        if len(drafted) == 1:
            raise ValueError("draft blew up")
        return real_ticket(case, duplicates)

    real_ticket = pipeline.ticket
    monkeypatch.setattr(pipeline, "ticket", ticket_failing_once)
    first, second = [members[0] for members in triage(s, rerun=False, use_model=False).clusters.values()]
    assert first.verdict.category == Category.unknown and "draft blew up" in first.verdict.root_cause
    assert first.draft is None and second.draft is not None
    assert Store(s.storage.path).get_case(first.id).verdict.category == Category.unknown


def test_timeout_is_passed_to_the_model_call():
    """The role's timeout is passed on to the cloud model call."""
    assert llm.litellm_options(ModelSettings(timeout_s=42))["timeout"] == 42


# --- doctor --models ------------------------------------------------------------------

def _ollama_settings(**kw):
    """Settings for the project's Ollama, with these reader options."""
    return Settings.model_validate({
        "models": {"reader": {"provider": "ollama_chat", "name": "qwen3.5:4b",
                              "base_url": "http://127.0.0.1:11435", "num_ctx": 8192, **kw},
                   "vision": {"provider": "ollama_chat", "name": "text-only",
                              "base_url": "http://127.0.0.1:11435"}},
        "network": {"allow": ["localhost:11435"]},
    })


def test_doctor_models_reports_pulled_missing_and_capabilities(monkeypatch):
    """`tessella doctor --models` says which models are pulled, and warns when a model's context is
    too small or a vision model cannot read images."""
    monkeypatch.setattr(model_health, "_free_memory_bytes", lambda: 64 * 2**30)
    with respx.mock:
        respx.get("http://127.0.0.1:11435/api/tags").mock(return_value=httpx.Response(
            200, json={"models": [{"name": "qwen3.5:4b", "size": 3 * 2**30},
                                  {"name": "text-only:latest", "size": 2**30}]}))
        respx.post("http://127.0.0.1:11435/api/show").mock(side_effect=lambda req: httpx.Response(
            200, json={"capabilities": ["completion"] + (
                ["vision"] if json.loads(req.content)["model"] == "qwen3.5:4b" else []),
                "model_info": {"qwen35.context_length": 4096}}))
        checks = model_health.check(_ollama_settings())
    text = [(c.role, c.ok, c.message) for c in checks]
    assert ("reader", True, "qwen3.5:4b is pulled on http://127.0.0.1:11435") in text
    assert any(r == "reader" and ok is False and "context length 4096" in m for r, ok, m in text)
    assert any(r == "vision" and ok is False and "cannot read images" in m for r, ok, m in text)


def test_doctor_models_says_when_the_server_is_down():
    """`tessella doctor --models` asks whether the model server is running when it cannot be
    reached."""
    with respx.mock:
        respx.get("http://127.0.0.1:11435/api/tags").mock(side_effect=httpx.ConnectError("down"))
        [check, *_] = model_health.check(_ollama_settings())
    assert check.ok is False and "is the model server running" in check.message


def test_doctor_models_flags_a_host_missing_from_the_allowlist():
    """`tessella doctor --models` says when the model server's host is not in network.allow."""
    s = _ollama_settings(base_url="http://10.0.0.5:11434")
    [check, *_] = model_health.check(s)
    assert check.ok is False and "not in network.allow" in check.message


# --- what a report, a CI artifact or a web page must not be able to do -----------------


def test_a_test_id_is_one_argument_of_the_rerun_command():
    """A test id comes from a report: spaces or dashes in it never add options to the re-run
    command (pytest's --basetemp, for one, deletes the folder it is given)."""
    cmd = rerun.command_line("pytest {test_id} -q", "tests/a.py::t[x --basetemp=/home/me]")
    assert cmd == ["pytest", "tests/a.py::t[x --basetemp=/home/me]", "-q"]


def test_the_dashboard_serves_pictures_only_and_never_as_a_page(tmp_path):
    """A screenshot path stored on a case may come from another machine's store. Only a picture
    is served, marked so a browser never runs it; a key file or an HTML page is not served."""
    shot, page, key = tmp_path / "s.png", tmp_path / "x.html", tmp_path / "id_rsa"
    for path in (shot, page, key):
        path.write_bytes(b"data")
    s = Settings()
    s.storage.path = str(tmp_path / "t.sqlite")
    case = _case()
    case.screenshots = [str(shot), str(page), str(key)]
    Store(s.storage.path).save_case(case)
    client = TestClient(create_app(s))
    first = client.get("/cases/c1/image/0")
    assert first.status_code == 200 and first.headers["content-security-policy"] == "sandbox"
    assert first.headers["x-content-type-options"] == "nosniff"
    assert client.get("/cases/c1/image/1").status_code == 404
    assert client.get("/cases/c1/image/2").status_code == 404


def test_only_pictures_are_attached_to_a_ticket(tmp_path):
    """Approving uploads the draft's images to the board: a path that is not a picture (a key
    file named by a merged store) is never uploaded, whatever the redaction setting."""
    shot, key = tmp_path / "s.png", tmp_path / "id_rsa"
    shot.write_bytes(b"png")
    key.write_bytes(b"secret")
    s = Settings()
    s.screenshots.redact = "off"
    draft = Draft(kind=DraftKind.ticket, title="t", body="b", images=[str(shot), str(key)])
    assert redact_image.for_upload(draft, s).images == [str(shot)]


def test_a_run_link_sends_no_token_to_an_unknown_host(tmp_path, monkeypatch):
    """The link decides where a CI token goes, so a link to a host that is neither a known CI
    service nor in network.allow, or one that is not https, is refused before any request."""
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    with respx.mock:
        route = respx.get(url__regex=".*")
        with pytest.raises(net.EgressBlocked, match="not a known CI service"):
            ci_artifacts.fetch("https://evil.example/o/r/actions/runs/9", tmp_path)
        with pytest.raises(ValueError, match="only https"):
            ci_artifacts.fetch("http://github.com/o/r/actions/runs/9", tmp_path)
        assert not route.called


def test_the_local_dashboard_answers_only_to_this_machine(tmp_path):
    """Without sign-in, a request for another host name (a web page that pointed its own domain
    at 127.0.0.1) is refused; this machine's names still work."""
    s = Settings()
    s.storage.path = str(tmp_path / "t.sqlite")
    app = create_app(s)
    answer_only_to_this_machine(app)
    assert TestClient(app, base_url="http://evil.example:8484").get("/").status_code == 400
    assert TestClient(app, base_url="http://127.0.0.1:8484").get("/").status_code == 200
    assert TestClient(app, base_url="http://localhost:8484").get("/").status_code == 200


def test_fail_open_helpers_carry_on_or_raise_as_promised():
    """`quietly` turns any error into the fallback, `contained` into the caller's result, and
    `noting_failure` records the error but still raises it."""
    def boom():
        """A step that always fails."""
        raise KeyError("x")

    assert fail_open.quietly("step", boom, "fallback") == "fallback"
    assert fail_open.contained(boom, lambda error: type(error).__name__) == "KeyError"
    noted = []
    with pytest.raises(KeyError), fail_open.noting_failure(noted.append):
        boom()
    assert [type(error) for error in noted] == [KeyError]
