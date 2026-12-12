"""Tests for trace_qnx.envfile: the .env loader used by the CLI."""

from __future__ import annotations

import os

import pytest

from trace_qnx.envfile import ALLOWED, load_env, parse


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("TRACE_ENV_FILE", raising=False)
    for key in ALLOWED:
        monkeypatch.delenv(key, raising=False)
    yield
    for key in ALLOWED:  # load_env writes os.environ directly
        os.environ.pop(key, None)


def test_parse_accepts_common_forms() -> None:
    text = "# comment\n\nA=1\nexport B = 'two words'\nC=\"x # y\"  # trailing\nD=plain # trailing\nnonsense\nE=\n"
    assert parse(text) == {"A": "1", "B": "two words", "C": "x # y", "D": "plain", "E": ""}


def test_loads_nearest_file_up_to_repository_root(tmp_path) -> None:
    (tmp_path / ".git").mkdir()
    deep = tmp_path / "examples" / "demo"
    deep.mkdir(parents=True)
    (tmp_path / ".env").write_text("﻿OPENAI_API_KEY=test-key\nTRACE_AI_MODEL=m1\n", encoding="utf-8")
    assert load_env(deep) == (tmp_path / ".env").resolve()
    assert os.environ["OPENAI_API_KEY"] == "test-key" and os.environ["TRACE_AI_MODEL"] == "m1"


def test_search_stops_at_the_repository_root(tmp_path) -> None:
    (tmp_path / ".env").write_text("OPENAI_API_KEY=outside\n", encoding="utf-8")
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    assert load_env(repo) is None
    assert "OPENAI_API_KEY" not in os.environ


def test_real_environment_wins_and_other_names_are_ignored(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "from-shell")
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    (tmp_path / ".env").write_text("OPENAI_API_KEY=from-file\nOPENAI_BASE_URL=http://example.invalid\n"
                                   "TRACE_AI_EFFORT=\n", encoding="utf-8")
    load_env(tmp_path)
    assert os.environ["OPENAI_API_KEY"] == "from-shell"
    assert "OPENAI_BASE_URL" not in os.environ and "TRACE_AI_EFFORT" not in os.environ


def test_env_file_override_and_opt_out(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / ".env").write_text("OPENAI_API_KEY=ignored\n", encoding="utf-8")
    monkeypatch.setenv("TRACE_ENV_FILE", "")
    assert load_env(tmp_path) is None and "OPENAI_API_KEY" not in os.environ
    named = tmp_path / "keys.env"
    named.write_text("OPENAI_API_KEY=named\n", encoding="utf-8")
    monkeypatch.setenv("TRACE_ENV_FILE", str(named))
    assert load_env(tmp_path) == named and os.environ["OPENAI_API_KEY"] == "named"
