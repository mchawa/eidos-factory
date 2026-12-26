"""Tests for Open Factory Spec v0.1 and x-eidos configuration loading."""

from __future__ import annotations

from pathlib import Path

import pytest

from eidos_factory.config import FactoryConfigError, load_factory_config, parse_factory_yaml

MINIMAL_YAML = """
schemaVersion: "0.1"
name: test-factory
repositories:
  - owner: mchawa
    name: eidos-factory
workerDefaults:
  harness: goose
  runner: k8s-gvisor-small
secrets:
  - OPENAI_API_KEY
x-eidos:
  providers:
    openai:
      apiKeyEnv: OPENAI_API_KEY
      maxConcurrentRuns: 10
      backoffMaxRetries: 3
"""


def test_repo_factory_yaml_loads_cleanly() -> None:
    """Validate the repository root factory.yaml parses without errors."""
    repo_root = Path(__file__).resolve().parents[1]
    cfg = load_factory_config(repo_root / "factory.yaml")
    assert cfg.schema_version == "0.1"
    assert cfg.name == "eidos-factory"
    assert cfg.x_eidos.spec_approval.status_context == "eidos/spec-approved"
    assert cfg.x_eidos.merge_policy.mode == "human"


def test_duplicate_yaml_keys_rejected() -> None:
    """Verify INV-CONFIG-DUPLICATE-KEY-REJECTION: duplicate YAML mapping keys fail closed."""
    bad_yaml = """
schemaVersion: "0.1"
name: first
name: second
repositories:
  - owner: mchawa
    name: eidos-factory
workerDefaults:
  harness: goose
  runner: k8s-gvisor-small
"""
    with pytest.raises(FactoryConfigError, match="Duplicate YAML key 'name'"):
        parse_factory_yaml(bad_yaml)


@pytest.mark.parametrize(
    "bad_secret",
    [
        "sk-1234567890abcdef1234",
        "ghp_1234567890abcdef1234",
        "glpat-1234567890abcdef",
        "lowercase_key",
    ],
)
def test_literal_secrets_rejected(bad_secret: str) -> None:
    """Verify INV-CONFIG-NO-LITERAL-SECRETS: literal secrets and invalid env names are rejected."""
    yaml_text = MINIMAL_YAML.replace("OPENAI_API_KEY", bad_secret, 1)
    with pytest.raises(FactoryConfigError):
        parse_factory_yaml(yaml_text)


def test_invalid_provider_secret_and_runner_and_root(tmp_path: Path) -> None:
    """Reject literal keys in provider apiKeyEnv, path-like runner names, bad YAML, and non-dict roots."""
    with pytest.raises(FactoryConfigError):
        parse_factory_yaml(MINIMAL_YAML.replace("apiKeyEnv: OPENAI_API_KEY", "apiKeyEnv: sk-1234567890abcdef1234"))

    with pytest.raises(FactoryConfigError, match="simple identifier"):
        parse_factory_yaml(MINIMAL_YAML.replace("runner: k8s-gvisor-small", "runner: ../escape"))

    with pytest.raises(FactoryConfigError, match="Invalid YAML syntax"):
        parse_factory_yaml("schemaVersion: [unclosed")

    with pytest.raises(FactoryConfigError, match="YAML mapping"):
        parse_factory_yaml("- just\n- a\n- list\n")

    with pytest.raises(FactoryConfigError, match="non-scalar YAML key"):
        parse_factory_yaml("[a, b]: value\n")

    with pytest.raises(FactoryConfigError, match="single YAML document"):
        parse_factory_yaml(MINIMAL_YAML + "\n---\nname: second\n")

    # YAML 1.2.2 (fastyaml-rs): yes/no/on/off are strings rather than booleans
    yes_cfg = parse_factory_yaml(MINIMAL_YAML.replace("name: test-factory", "name: yes"))
    assert yes_cfg.name == "yes"

    with pytest.raises(FactoryConfigError, match="not found"):
        load_factory_config(tmp_path / "missing.yaml")

    with pytest.raises(FactoryConfigError):
        parse_factory_yaml(MINIMAL_YAML + "\nunknownTopLevelKey: true\n")


def test_forge_and_temporal_config_validation() -> None:
    """Validate GitHub/GitLab repository config, Temporal settings, and secret/URL checks."""
    extended = """
schemaVersion: "0.1"
name: test-factory
repositories:
  - owner: mchawa
    name: demo
    forge: gitlab
    tokenEnv: GITLAB_TOKEN
    webhookSecretEnv: GITLAB_WEBHOOK_TOKEN
    apiBaseUrl: https://gitlab.example/api/v4/
workerDefaults:
  harness: goose
  runner: k8s-gvisor-small
x-eidos:
  temporal:
    address: temporal.internal:7233
    namespace: factory
    taskQueue: eidos-prod
"""
    cfg = parse_factory_yaml(extended)
    repo = cfg.repositories[0]
    assert repo.forge == "gitlab"
    assert repo.token_env == "GITLAB_TOKEN"
    assert repo.webhook_secret_env == "GITLAB_WEBHOOK_TOKEN"
    assert repo.api_base_url == "https://gitlab.example/api/v4"
    assert cfg.x_eidos.temporal.namespace == "factory"
    assert cfg.x_eidos.temporal.task_queue == "eidos-prod"

    with pytest.raises(FactoryConfigError):
        parse_factory_yaml(extended.replace("tokenEnv: GITLAB_TOKEN", "tokenEnv: glpat-1234567890abcdef"))
    with pytest.raises(FactoryConfigError):
        parse_factory_yaml(extended.replace("tokenEnv: GITLAB_TOKEN", 'tokenEnv: "GITLAB_TOKEN\\n"'))
    for bad_url in (
        "ftp://gitlab.example",
        "http://gitlab.example/api/v4",
        "https://",
        "https://:8080/api/v4",
        "https://oauth2:glpat-1234567890abcdef@gitlab.example/api/v4",
        "https://gitlab.example/api/v4?token=1",
    ):
        with pytest.raises(FactoryConfigError, match="apiBaseUrl"):
            parse_factory_yaml(extended.replace("https://gitlab.example/api/v4/", bad_url))

    # H11/H1/H3 + Blocker #4/Warning #6 regressions: merge keys (even after plain-scalar apostrophes),
    # scalar/mapping aliases, block-scalar prose safety, null multi-doc, missing mutations, forbidden apiKeyEnv
    with pytest.raises(FactoryConfigError, match=r"anchors/aliases|merge keys"):
        parse_factory_yaml(
            'schemaVersion: "0.1"\nname: t\nbase: &b\n  k: 1\nrepositories:\n  - <<: *b\n    owner: a\n    name: b\n'
        )
    with pytest.raises(FactoryConfigError, match="merge keys"):
        parse_factory_yaml(
            'schemaVersion: "0.1"\nname: it\'s fine\nrepositories:\n  - <<: {owner: a}\n    name: b\n'
            "workerDefaults:\n  harness: goose\n  runner: r\n"
        )
    with pytest.raises(FactoryConfigError, match="merge keys"):
        parse_factory_yaml(
            'schemaVersion: "0.1"\nname: hello \'world\nrepositories:\n  - <<: {owner: a}\n    name: b\n'
            "workerDefaults:\n  harness: goose\n  runner: r\n"
        )
    with pytest.raises(FactoryConfigError, match="anchors/aliases"):
        parse_factory_yaml(
            'schemaVersion: "0.1"\nname: &s "payload"\nrepositories:\n  - owner: *s\n    name: *s\n'
            "workerDefaults:\n  harness: goose\n  runner: r\n"
        )
    # Block scalars containing `<<:` or `*alias` prose must NOT trigger false positives, and exit cleanly to next keys
    from eidos_factory.config import load_unique_yaml_mapping

    block_doc = load_unique_yaml_mapping("note: |\n  <<: not a merge key\n\n  *not_an_alias\nafter: ok\n")
    assert "<<: not a merge key" in block_doc["note"]
    assert block_doc["after"] == "ok"
    # Comma + *prose* and multiline next-line *prose* must NOT false-positive as aliases
    prose_doc = load_unique_yaml_mapping("note: handles foo, *all* cases\ndetails:\n  first line\n  *second* line\n")
    assert prose_doc["note"] == "handles foo, *all* cases"
    assert prose_doc["details"] == "first line *second* line"
    # Comma, bracket, aligned sequence/next-line plain-scalar, and flow `foo:'bar` quotes must NOT mask anchors/aliases/merge keys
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
    with pytest.raises(FactoryConfigError, match="single YAML document"):
        parse_factory_yaml("---\n---\n" + MINIMAL_YAML)
    with pytest.raises(FactoryConfigError, match="mutations"):
        parse_factory_yaml(MINIMAL_YAML + "  specApproval:\n    hashSections:\n      - expect\n")
    with pytest.raises(FactoryConfigError, match="Forbidden control-plane"):
        parse_factory_yaml(MINIMAL_YAML.replace("apiKeyEnv: OPENAI_API_KEY", "apiKeyEnv: DATABASE_URL"))


def test_binary_config_file_raises_config_error(tmp_path: Path) -> None:
    """Ensure unreadable/non-UTF-8 config files raise FactoryConfigError."""
    bad = tmp_path / "factory.yaml"
    bad.write_bytes(b"\xff\xfe\x00\x01")
    with pytest.raises(FactoryConfigError, match="Could not read"):
        load_factory_config(bad)


def test_holdout_suite_config_validation_forbids_unsafe_host_exec() -> None:
    """Verify x-eidos.holdout parses valid settings and strictly forbids allow_unsafe_host_exec."""
    cfg = parse_factory_yaml(
        MINIMAL_YAML
        + "  holdout:\n"
        + "    suiteDir: /opt/holdout-suite\n"
        + "    command:\n"
        + "      - pytest\n"
        + "      - -q\n"
        + "    timeoutSeconds: 180\n"
        + "    image: ghcr.io/mchawa/eidos-factory/worker:0.1\n"
        + "    cpus: '1.5'\n"
        + "    memory: 1g\n"
        + "    pidsLimit: 128\n"
    )
    assert cfg.x_eidos.holdout is not None
    assert cfg.x_eidos.holdout.suite_dir == "/opt/holdout-suite"
    assert cfg.x_eidos.holdout.command == ["pytest", "-q"]
    assert cfg.x_eidos.holdout.timeout_seconds == 180
    assert cfg.x_eidos.holdout.pids_limit == 128

    # Repo-supplied factory.yaml must NEVER enable allow_unsafe_host_exec
    with pytest.raises(FactoryConfigError):
        parse_factory_yaml(
            MINIMAL_YAML
            + "  holdout:\n"
            + "    suiteDir: /opt/holdout-suite\n"
            + "    command: [pytest]\n"
            + "    allow_unsafe_host_exec: true\n"
        )
    # Comma in suiteDir or invalid resource strings rejected
    with pytest.raises(FactoryConfigError):
        parse_factory_yaml(MINIMAL_YAML + "  holdout:\n    suiteDir: /opt/a,b\n    command: [pytest]\n")
    with pytest.raises(FactoryConfigError):
        parse_factory_yaml(MINIMAL_YAML + "  holdout:\n    suiteDir: /opt/h\n    command: [pytest]\n    cpus: bad\n")
