"""Resolve the installed Aegis version for the OTel instrumentation scope."""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _dist_version


def aegis_version() -> str:
    # Dist name is the placeholder "aegis-placeholder"; fall back if renamed or
    # run from an uninstalled checkout. Version is only a scope label.
    try:
        return _dist_version("aegis-placeholder")
    except PackageNotFoundError:
        return "0.0.0"
