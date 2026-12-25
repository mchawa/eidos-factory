"""Deterministic verification gatekeeper executed outside agent sandboxes."""

from eidos_factory.gatekeeper.contract_hash import (
    DEFAULT_HASH_SECTIONS,
    compute_contract_hash,
    verify_contract_hash,
)

__all__ = [
    "DEFAULT_HASH_SECTIONS",
    "compute_contract_hash",
    "verify_contract_hash",
]
