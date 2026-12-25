"""Deterministic verification gatekeeper executed outside agent sandboxes."""

from eidos_factory.gatekeeper.contract_hash import (
    DEFAULT_HASH_SECTIONS,
    compute_contract_hash,
    verify_contract_hash,
)
from eidos_factory.gatekeeper.protected_paths import (
    extract_patch_paths,
    find_protected_path_violations,
)

__all__ = [
    "DEFAULT_HASH_SECTIONS",
    "compute_contract_hash",
    "extract_patch_paths",
    "find_protected_path_violations",
    "verify_contract_hash",
]
