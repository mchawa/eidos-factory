"""Tests for Pydantic config schemas, strict YAML 1.2.2 frontmatter loading, secret allowlists, and ceilings."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from factory_core.config import (
    DEFAULT_PROTECTED_PATHS,
    FactoryConfig,
    FactoryConfigError,
    HoldoutSuiteConfig,
    load_unique_yaml_mapping,
    parse_allowed_secret_envs,
    parse_concurrency_ceiling,
    validate_concurrency_limit,
    validate_secret_env_name,
)
from factory_core.db.seed import build_factory_config_snapshot


def test_default_factory_config_snapshot() -> None:
    """Validate canonical DB-backed default FactoryConfig snapshot and protected paths."""
    cfg = build_factory_config_snapshot()
    assert cfg.schema_version == "0.1"
    assert cfg.name == "eidos-factory"
    assert cfg.x_eidos.spec_approval.status_context == "eidos/spec-approved"
    assert cfg.x_eidos.merge_policy.mode == "human"
    assert list(DEFAULT_PROTECTED_PATHS) == cfg.x_eidos.protected_paths
    assert "factory.yaml" not in cfg.x_eidos.protected_paths
    assert "workers/**" not in cfg.x_eidos.protected_paths
    assert "runners/**" not in cfg.x_eidos.protected_paths


def test_duplicate_yaml_keys_rejected() -> None:
    """Verify INV-CONFIG-DUPLICATE-KEY-REJECTION: load_unique_yaml_mapping rejects duplicate keys."""
    bad_yaml = "name: first\nname: second\n"
    with pytest.raises(FactoryConfigError, match="Duplicate YAML key 'name'"):
        load_unique_yaml_mapping(bad_yaml)


@pytest.mark.parametrize(
    "bad_secret",
    [
        "sk-1234567890abcdef1234",
        "ghp_1234567890abcdef1234",
        "glpat-1234567890abcdef",
        "AIzaSyABCDEFGHIJKLMNOPQRSTUV",
        "lowercase_key",
    ],
)
def test_literal_secrets_rejected(bad_secret: str) -> None:
    """Verify INV-CONFIG-NO-LITERAL-SECRETS: literal secrets and invalid env names are rejected."""
    with pytest.raises(ValueError):
        validate_secret_env_name(bad_secret, sandbox_secret=True)
    with pytest.raises(ValidationError):
        FactoryConfig.model_validate(
            {
                "schemaVersion": "0.1",
                "name": "test",
                "repositories": [{"owner": "o", "name": "r"}],
                "workerDefaults": {"harness": "goose", "runner": "db-managed"},
                "secrets": [bad_secret],
            }
        )


def test_secret_allowlist_and_concurrency_ceiling_helpers() -> None:
    """Verify FACTORY_ALLOWED_SECRET_ENVS and FACTORY_MAX_CONCURRENCY_CEILING validation helpers."""
    assert parse_allowed_secret_envs(None) is None
    assert parse_allowed_secret_envs("  ,  ") is None
    allowed = parse_allowed_secret_envs("OPENAI_API_KEY, GITHUB_TOKEN, OPENAI_API_KEY")
    assert allowed == ("OPENAI_API_KEY", "GITHUB_TOKEN")
    assert validate_secret_env_name("OPENAI_API_KEY", allowed_envs=allowed, sandbox_secret=True) == "OPENAI_API_KEY"
    assert validate_secret_env_name("GITHUB_TOKEN", allowed_envs=allowed, sandbox_secret=False) == "GITHUB_TOKEN"
    with pytest.raises(ValueError, match="Forbidden control-plane"):
        validate_secret_env_name("GITHUB_TOKEN", allowed_envs=allowed, sandbox_secret=True)
    with pytest.raises(ValueError, match="FACTORY_ALLOWED_SECRET_ENVS"):
        validate_secret_env_name("GEMINI_API_KEY", allowed_envs=allowed, sandbox_secret=True)
    with pytest.raises(ValueError):
        parse_allowed_secret_envs("sk-1234567890abcdef1234")

    assert parse_concurrency_ceiling(None) is None
    assert parse_concurrency_ceiling("40") == 40
    assert validate_concurrency_limit(40, ceiling=40) == 40
    with pytest.raises(ValueError, match="FACTORY_MAX_CONCURRENCY_CEILING"):
        validate_concurrency_limit(41, ceiling=40)
    with pytest.raises(ValueError):
        parse_concurrency_ceiling("0")
    with pytest.raises(ValueError):
        parse_concurrency_ceiling("abc")


def test_unique_yaml_mapping_hardening_and_models() -> None:
    """Verify anchors, aliases, merge keys, multi-doc streams, and HoldoutSuiteConfig extra-forbid checks."""
    with pytest.raises(FactoryConfigError, match="Invalid YAML syntax"):
        load_unique_yaml_mapping("schemaVersion: [unclosed")
    with pytest.raises(FactoryConfigError, match="YAML mapping"):
        load_unique_yaml_mapping("- just\n- a\n- list\n")
    with pytest.raises(FactoryConfigError, match="non-scalar YAML key"):
        load_unique_yaml_mapping("[a, b]: value\n")
    with pytest.raises(FactoryConfigError, match="single YAML document"):
        load_unique_yaml_mapping("a: 1\n---\nb: 2\n")
    assert load_unique_yaml_mapping("name: yes\n")["name"] == "yes"

    block_doc = load_unique_yaml_mapping("note: |\n  <<: not a merge key\n\n  *not_an_alias\nafter: ok\n")
    assert "<<: not a merge key" in block_doc["note"]
    assert block_doc["after"] == "ok"

    prose_doc = load_unique_yaml_mapping("note: handles foo, *all* cases\ndetails:\n  first line\n  *second* line\n")
    assert prose_doc["note"] == "handles foo, *all* cases"

    for sneaky_yaml in (
        "note: hello, 'world\nbase: &b\n  k: 1\n",
        "note: foo['bar\nbase: &b\n  k: 1\n",
        "note: hello\n  'world\nbase: &b\n  k: 1\n",
        "items: [hello\n  'world, &b 1]\n",
        "items:\n  - hello\n    'world\nbase: &b\n  k: 1\n# '\n",
        "note:\n  hello\n  'world\nbase: &b\n  k: 1\n# '\n",
        "items: [foo:'bar]\nbase: &b\n  k: 1\n# '\n",
        "items:\n  - hello\n    'world\nm:\n  <<: {k: 1}\n# '\n",
        "a: !!str &x val\nb: *x\n",
    ):
        with pytest.raises(FactoryConfigError, match=r"anchors/aliases|merge keys"):
            load_unique_yaml_mapping(sneaky_yaml)

    hc = HoldoutSuiteConfig(suiteDir="/opt/holdout-suite", command=["pytest", "-q"], timeoutSeconds=180)
    assert hc.suite_dir == "/opt/holdout-suite"
    with pytest.raises(ValidationError):
        HoldoutSuiteConfig.model_validate(
            {"suiteDir": "/opt/holdout-suite", "command": ["pytest"], "allow_unsafe_host_exec": True}
        )
    with pytest.raises(ValidationError):
        HoldoutSuiteConfig(suiteDir="/opt/a,b", command=["pytest"])
    with pytest.raises(ValidationError):
        HoldoutSuiteConfig(suiteDir="/opt/h", command=["pytest"], cpus="bad")
