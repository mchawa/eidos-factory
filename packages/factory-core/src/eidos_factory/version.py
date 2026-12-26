"""Package version metadata for the eidos_factory namespace."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("eidos-factory-core")
except PackageNotFoundError:  # pragma: no cover
    __version__ = "0.1.0"

__all__ = ["__version__"]
