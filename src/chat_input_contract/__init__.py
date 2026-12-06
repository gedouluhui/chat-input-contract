"""Offline contracts for chat preprocessing. Capture is an optional dependency."""
from ._version import __version__
from .core import compare_snapshots, validate_snapshot
from .errors import ContractError

__all__ = ['compare_snapshots', 'validate_snapshot', 'ContractError', '__version__']
