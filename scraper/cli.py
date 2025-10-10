"""Command line interface for the FSNAU river level scraper."""

from __future__ import annotations

from .river_levels import main

__all__ = ["main"]

if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
