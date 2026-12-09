"""Python version compatibility helpers."""
import sys

if sys.version_info >= (3, 11):
    import tomllib
else:
    tomllib = None

__all__ = ["tomllib"]
