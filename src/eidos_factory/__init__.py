"""Eidos Factory: high-concurrency software factory control plane for Eidos."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("eidos-factory")
except PackageNotFoundError:  # pragma: no cover
    __version__ = "0.1.0"

__all__ = ["__version__"]
