"""Deterministic verification gatekeeper executed outside agent sandboxes."""

from eidos_factory.gatekeeper.contract_hash import (
    DEFAULT_HASH_SECTIONS,
    compute_contract_hash,
    verify_contract_hash,
)
from eidos_factory.gatekeeper.holdout import (
    DockerHoldoutConfig,
    HoldoutSuiteResult,
    build_holdout_docker_command,
    run_holdout_suite,
)
from eidos_factory.gatekeeper.protected_paths import (
    extract_patch_paths,
    extract_patch_symlink_paths,
    find_protected_path_violations,
)
from eidos_factory.gatekeeper.spec_approval import (
    SpecApprovalCheckResult,
    SpecApprovalError,
    compute_delta_contract_hash,
    evaluate_spec_approval,
    extract_delta_mutations,
    parse_spec_delta_frontmatter,
)

__all__ = [
    "DEFAULT_HASH_SECTIONS",
    "DockerHoldoutConfig",
    "HoldoutSuiteResult",
    "SpecApprovalCheckResult",
    "SpecApprovalError",
    "build_holdout_docker_command",
    "compute_contract_hash",
    "compute_delta_contract_hash",
    "evaluate_spec_approval",
    "extract_delta_mutations",
    "extract_patch_paths",
    "extract_patch_symlink_paths",
    "find_protected_path_violations",
    "parse_spec_delta_frontmatter",
    "run_holdout_suite",
    "verify_contract_hash",
]
