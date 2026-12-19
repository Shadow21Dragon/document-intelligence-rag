"""`python -m docint ...` entry point (JSON CLI; see docint.cli)."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
