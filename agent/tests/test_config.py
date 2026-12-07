"""Tests for agent.config.load_config.

Property 1 (config overrides and absolute paths) is checked with example tables.
Every test starts with AMLCP_BACKEND and AMLCP_LLM_PROVIDER cleared, so the
caller's shell cannot leak in.
"""
import json
import os
import re
from pathlib import Path

import pytest

from agent.config import ConfigError, load_config

# Computed from this file, not from agent.config, so the check is independent.
REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = REPO_ROOT / "config.json"
DIR_KEYS = ("data_dir", "typology_dir", "media_dir", "audit_dir", "cache_dir")


@pytest.fixture(autouse=True)
def clear_overrides(monkeypatch):
    monkeypatch.delenv("AMLCP_BACKEND", raising=False)
    monkeypatch.delenv("AMLCP_LLM_PROVIDER", raising=False)
    for name in ("AMLCP_PROJECT", "AMLCP_ACCOUNT_ID", "AWS_DEFAULT_REGION", "AMLCP_OPENROUTER_SECRET_NAME",
                 "AMLCP_GEMINI_SECRET_NAME", "AMLCP_ANTHROPIC_SECRET_NAME"):
        monkeypatch.delenv(name, raising=False)


def file_values() -> dict:
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def test_reads_default_keys(monkeypatch, tmp_path):
    """With no path, config.json is read from the repo root, whatever the
    working directory.

    **Validates: Requirements 1.1**
    """
    monkeypatch.chdir(tmp_path)
    on_disk = file_values()
    config = load_config()
    assert set(config) == set(on_disk)
    for key in ("backend", "llm_provider", "prompt_version", "confidence_threshold", "providers", *DIR_KEYS):
        assert key in config, key
    for key, value in on_disk.items():
        if key not in DIR_KEYS:
            assert config[key] == value, key


@pytest.mark.parametrize("provider", [None, "gemini"], ids=["provider-unset", "provider-set"])
@pytest.mark.parametrize("backend", ["aws", "local", "on-prem"])
def test_backend_override(monkeypatch, backend, provider):
    """Property 1: AMLCP_BACKEND replaces `backend`, `llm_provider` follows its
    own variable or the file, and config.json is not modified.

    **Validates: Requirements 1.2**
    """
    before = CONFIG_PATH.read_bytes()
    monkeypatch.setenv("AMLCP_PROJECT", "my-aml")  # the aws backend requires the project settings
    monkeypatch.setenv("AMLCP_ACCOUNT_ID", "123456789012")
    monkeypatch.setenv("AMLCP_BACKEND", backend)
    if provider is not None:
        monkeypatch.setenv("AMLCP_LLM_PROVIDER", provider)
    config = load_config()
    assert config["backend"] == backend
    assert config["llm_provider"] == (provider or file_values()["llm_provider"])
    assert CONFIG_PATH.read_bytes() == before


@pytest.mark.parametrize("backend", [None, "aws"], ids=["backend-unset", "backend-set"])
@pytest.mark.parametrize("provider", ["gemini", "anthropic", "mock"])
def test_llm_provider_override(monkeypatch, provider, backend):
    """Property 1: AMLCP_LLM_PROVIDER replaces `llm_provider`, `backend` follows
    its own variable or the file, and config.json is not modified.

    **Validates: Requirements 1.3**
    """
    before = CONFIG_PATH.read_bytes()
    monkeypatch.setenv("AMLCP_PROJECT", "my-aml")  # the aws backend requires the project settings
    monkeypatch.setenv("AMLCP_ACCOUNT_ID", "123456789012")
    monkeypatch.setenv("AMLCP_LLM_PROVIDER", provider)
    if backend is not None:
        monkeypatch.setenv("AMLCP_BACKEND", backend)
    config = load_config()
    assert config["llm_provider"] == provider
    assert config["backend"] == (backend or file_values()["backend"])
    assert CONFIG_PATH.read_bytes() == before


@pytest.mark.parametrize("env_value", [None, ""], ids=["unset", "empty"])
def test_no_override_uses_file(monkeypatch, env_value):
    """Property 1: an unset or empty variable keeps the file value.

    **Validates: Requirements 1.2, 1.3**
    """
    if env_value is not None:
        monkeypatch.setenv("AMLCP_BACKEND", env_value)
        monkeypatch.setenv("AMLCP_LLM_PROVIDER", env_value)
    on_disk = file_values()
    config = load_config()
    assert config["backend"] == on_disk["backend"]
    assert config["llm_provider"] == on_disk["llm_provider"]


@pytest.mark.parametrize("source", ["default-file", "explicit-path"])
def test_dirs_are_absolute_under_repo_root(monkeypatch, tmp_path, source):
    """Property 1: directory keys become absolute paths under the repo root,
    independent of the working directory and of where the config file lives.

    **Validates: Requirements 1.4**
    """
    written = file_values()
    path = None
    if source == "explicit-path":
        written["data_dir"] = "data/elsewhere"  # shows `path` is the file that was read
        alt = tmp_path / "alt-config.json"
        alt.write_text(json.dumps(written), encoding="utf-8")
        path = str(alt)
    monkeypatch.chdir(tmp_path)
    config = load_config(path)
    for key in DIR_KEYS:
        value = config[key]
        assert isinstance(value, str), key
        assert os.path.isabs(value), key
        assert Path(value).is_relative_to(REPO_ROOT), key
        assert Path(value) == REPO_ROOT / written[key], key


# ---- project, account and secret names -------------------------------------------------

def test_no_account_specific_values_in_file():
    text = CONFIG_PATH.read_text(encoding="utf-8")
    assert not re.search(r"\d{12}", text)
    assert "buckets" not in file_values()


def test_local_default_needs_no_project(monkeypatch):
    config = load_config()
    assert config["backend"] == "local"
    assert "buckets" not in config


def test_buckets_derived_from_project_and_account(monkeypatch):
    monkeypatch.setenv("AMLCP_PROJECT", "my-aml")
    monkeypatch.setenv("AMLCP_ACCOUNT_ID", "123456789012")
    config = load_config()
    assert config["buckets"] == {kind: f"my-aml-{kind}-123456789012" for kind in ("raw", "curated", "eval", "audit")}


def test_aws_backend_without_variables_errors(monkeypatch):
    monkeypatch.setenv("AMLCP_BACKEND", "aws")
    with pytest.raises(ConfigError) as err:
        load_config()
    assert "AMLCP_PROJECT" in str(err.value) and "AMLCP_ACCOUNT_ID" in str(err.value)


@pytest.mark.parametrize("only", ["AMLCP_PROJECT", "AMLCP_ACCOUNT_ID"])
def test_only_one_variable_errors_and_hides_value(monkeypatch, only):
    value = "secretish-name" if only == "AMLCP_PROJECT" else "123456789012"
    monkeypatch.setenv(only, value)
    with pytest.raises(ConfigError) as err:
        load_config()
    msg = str(err.value)
    other = "AMLCP_ACCOUNT_ID" if only == "AMLCP_PROJECT" else "AMLCP_PROJECT"
    assert other in msg and value not in msg


@pytest.mark.parametrize("project,account,bad", [
    ("Bad_Name", "123456789012", "AMLCP_PROJECT"),
    ("ab", "123456789012", "AMLCP_PROJECT"),
    ("1abc", "123456789012", "AMLCP_PROJECT"),
    ("a" * 22, "123456789012", "AMLCP_PROJECT"),
    ("my-aml", "12345", "AMLCP_ACCOUNT_ID"),
    ("my-aml", "12345678901x", "AMLCP_ACCOUNT_ID"),
    ("my-aml", "1234567890123", "AMLCP_ACCOUNT_ID"),
])
def test_invalid_values_name_variable_not_value(monkeypatch, project, account, bad):
    monkeypatch.setenv("AMLCP_PROJECT", project)
    monkeypatch.setenv("AMLCP_ACCOUNT_ID", account)
    with pytest.raises(ConfigError) as err:
        load_config()
    msg = str(err.value)
    assert bad in msg and project not in msg and account not in msg


def test_secret_name_defaults_are_neutral():
    config = load_config()
    names = [config["anthropic_secret_name"], config["providers"]["gemini"]["secret_name"],
             config["providers"]["openrouter"]["secret_name"]]
    assert names == ["aml-copilot/anthropic-api-key", "aml-copilot/gemini-api-key", "aml-copilot/openrouter-api-key"]


def test_secret_name_overrides(monkeypatch):
    monkeypatch.setenv("AMLCP_OPENROUTER_SECRET_NAME", "team/or")
    monkeypatch.setenv("AMLCP_GEMINI_SECRET_NAME", "team/gem")
    monkeypatch.setenv("AMLCP_ANTHROPIC_SECRET_NAME", "team/anth")
    config = load_config()
    assert config["providers"]["openrouter"]["secret_name"] == "team/or"
    assert config["providers"]["gemini"]["secret_name"] == "team/gem"
    assert config["anthropic_secret_name"] == "team/anth"


def test_region_override(monkeypatch):
    assert load_config()["region"] == "us-east-1"
    monkeypatch.setenv("AWS_DEFAULT_REGION", "eu-west-1")
    assert load_config()["region"] == "eu-west-1"
