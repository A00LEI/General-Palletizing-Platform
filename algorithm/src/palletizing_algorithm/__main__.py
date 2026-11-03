"""Spawn-safe service entry; workers belong to the importable service module."""
from .service import main

if __name__ == '__main__':
    raise SystemExit(main())
