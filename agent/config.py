"""Configuration loading for the agent.

`load_config()` reads config.json at the repository root, lets environment variables
choose the backend and the LLM provider, and turns directory keys into absolute paths
anchored at the repository root. Nothing depends on the current working directory, so
the agent behaves the same on a laptop and on EC2.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = REPO_ROOT / "config.json"

# Environment variable -> config key it overrides.
ENV_OVERRIDES = {"AMLCP_BACKEND": "backend", "AMLCP_LLM_PROVIDER": "llm_provider"}

PROJECT_PATTERN = re.compile(r"^[a-z][a-z0-9-]{2,20}$")
ACCOUNT_PATTERN = re.compile(r"^[0-9]{12}$")
BUCKET_KINDS = ("raw", "curated", "eval", "audit")

# Environment variable -> where the secret name lives in the config.
# Each override replaces the name of the Secrets Manager secret that holds that provider's key.
SECRET_ENV_OVERRIDES = {
    "AMLCP_OPENROUTER_SECRET_NAME": ("providers", "openrouter", "secret_name"),
    "AMLCP_GEMINI_SECRET_NAME": ("providers", "gemini", "secret_name"),
    "AMLCP_ANTHROPIC_SECRET_NAME": ("anthropic_secret_name",),
}

# Config keys that hold directories.
DIR_KEYS = ("data_dir", "typology_dir", "media_dir", "audit_dir", "cache_dir")


class ConfigError(ValueError):
    """Invalid or missing project settings. Messages name variables, never their values."""


def _apply_project(config: dict) -> None:
    """Derive config["buckets"] from AMLCP_PROJECT and AMLCP_ACCOUNT_ID.

    Both unset: nothing happens (fine for the local backend; the aws backend is an error).
    Only one set, or an invalid value: ConfigError naming the variable.
    """
    project = os.environ.get("AMLCP_PROJECT") or ""
    account = os.environ.get("AMLCP_ACCOUNT_ID") or ""
    if not project and not account:
        if config.get("backend") == "aws":
            raise ConfigError(
                "Backend 'aws' needs AMLCP_PROJECT (a name such as 'my-aml') and AMLCP_ACCOUNT_ID "
                "(your 12-digit AWS account ID) to be set; they name the S3 buckets."
            )
        return
    if not project:
        raise ConfigError("AMLCP_PROJECT is not set. Set it together with AMLCP_ACCOUNT_ID.")
    if not account:
        raise ConfigError("AMLCP_ACCOUNT_ID is not set. Set it together with AMLCP_PROJECT.")
    if not PROJECT_PATTERN.fullmatch(project):
        raise ConfigError("AMLCP_PROJECT is invalid: use 3 to 21 characters, lowercase letters, digits and "
                          "hyphens, starting with a letter.")
    if not ACCOUNT_PATTERN.fullmatch(account):
        raise ConfigError("AMLCP_ACCOUNT_ID is invalid: it must be exactly 12 digits.")
    config["project"] = project
    config["account_id"] = account
    config["buckets"] = {kind: f"{project}-{kind}-{account}" for kind in BUCKET_KINDS}


def _apply_secret_names(config: dict) -> None:
    for env_var, path in SECRET_ENV_OVERRIDES.items():
        value = os.environ.get(env_var)
        if not value:
            continue
        node = config
        for part in path[:-1]:
            node = node.setdefault(part, {})
        node[path[-1]] = value


def load_config(path: str | None = None) -> dict:
    """Read config.json at the repo root (or `path`), apply env overrides,
    resolve directory keys to absolute paths against the repo root.

    - A non-empty AMLCP_BACKEND or AMLCP_LLM_PROVIDER replaces `backend` or
      `llm_provider`. An unset or empty variable keeps the file value.
    - Relative directory values are joined to the repo root, also when `path`
      names a file elsewhere. Absolute values are kept. Paths are returned as str.
    - AMLCP_PROJECT and AMLCP_ACCOUNT_ID together derive `buckets` as
      `<project>-raw|curated|eval|audit-<account>` (see ConfigError for the rules).
      AMLCP_OPENROUTER_SECRET_NAME, AMLCP_GEMINI_SECRET_NAME and AMLCP_ANTHROPIC_SECRET_NAME
      override the secret names. AWS_DEFAULT_REGION overrides `region`.
    - The file is only read, never written. Each call returns a new dict.
    """
    source = CONFIG_PATH if path is None else Path(path)
    config = json.loads(source.read_text(encoding="utf-8"))
    for env_var, key in ENV_OVERRIDES.items():
        value = os.environ.get(env_var)
        if value:
            config[key] = value
    region = os.environ.get("AWS_DEFAULT_REGION")
    if region:
        config["region"] = region
    _apply_project(config)
    _apply_secret_names(config)
    for key in DIR_KEYS:
        if key in config:
            config[key] = os.path.normpath(REPO_ROOT / config[key])
    return config
