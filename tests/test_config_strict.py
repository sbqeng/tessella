"""tessella.yaml: a misspelt or unknown setting is reported, never silently ignored."""

from __future__ import annotations

import pytest

from tessella import cli, config


def _load(tmp_path, text: str) -> config.Settings:
    """Settings loaded from a tessella.yaml with this text."""
    path = tmp_path / "tessella.yaml"
    path.write_text(text)
    return config.load(path)


def test_unknown_top_level_key_names_the_nearest_setting(tmp_path):
    """A misspelled top-level setting is an error that suggests the nearest real one."""
    with pytest.raises(config.ConfigError) as err:
        _load(tmp_path, "jria:\n  url: https://example.atlassian.net\n")
    assert "jria: unknown setting (did you mean jira?)" in str(err.value)


def test_unknown_nested_key_names_its_section(tmp_path):
    """A misspelled setting inside a section is an error naming the section and the nearest real
    setting."""
    with pytest.raises(config.ConfigError) as err:
        _load(tmp_path, "jira:\n  tokn_env: JIRA_TOKEN\n")
    assert "jira.tokn_env: unknown setting (did you mean token_env?)" in str(err.value)


def test_a_value_of_the_wrong_kind_is_explained(tmp_path):
    """A value of the wrong kind is an error naming the setting."""
    with pytest.raises(config.ConfigError) as err:
        _load(tmp_path, "rerun:\n  times: many\n")
    assert "rerun.times:" in str(err.value)


def test_every_problem_is_listed_at_once(tmp_path):
    """Every problem in the config is listed at once, not one per run."""
    with pytest.raises(config.ConfigError) as err:
        _load(tmp_path, "jria: {}\nnetwrk: {}\n")
    assert "jria" in str(err.value) and "netwrk" in str(err.value)


def test_the_older_single_model_block_still_loads(tmp_path):
    """An old config with a single `model:` block still loads, as the reader."""
    settings = _load(tmp_path, "model:\n  name: qwen3.5:4b\n")
    assert settings.models.reader.name == "qwen3.5:4b"


def test_the_shipped_example_configs_load():
    """The example configs shipped with Tessella load without errors."""
    for path in ("tessella.example.yaml", "examples/demo_shop/tessella.example.yaml"):
        config.load(path)


def test_the_command_reports_a_bad_config_without_a_traceback(tmp_path, monkeypatch, capsys):
    """A command with a bad config prints the problem and exits 2, without a traceback."""
    (tmp_path / "tessella.yaml").write_text("jria: {}\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", ["tessella", "report"])
    with pytest.raises(SystemExit) as exit_:
        cli.main()
    assert exit_.value.code == 2
    assert "did you mean jira?" in capsys.readouterr().out
