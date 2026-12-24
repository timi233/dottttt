"""Source-review compatibility imports; not a second lifecycle implementation.

The ordinary server owns these exact classes. Keep this facade for the
existing source-only reviews without adding a 113th installed Unix file.
"""
from server import OrdinaryDrainResult, OrdinaryRequestDrain, OrdinaryStorageClosing

__all__ = ("OrdinaryDrainResult", "OrdinaryRequestDrain", "OrdinaryStorageClosing")
