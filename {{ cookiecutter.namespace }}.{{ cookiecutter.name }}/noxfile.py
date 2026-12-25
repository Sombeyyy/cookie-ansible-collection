# /// script
# requires-python = ">=3.11"
# dependencies = ["nox", "antsibull-nox==1.11.2"]
# ///
"""Lint, test and build this collection: uv run noxfile.py"""

import sys
import tomllib
from pathlib import Path

import antsibull_nox
import nox

CONFIG = Path(__file__).with_name("antsibull-nox.toml")


def default_sessions() -> list[str]:
    """Return all checks, running ansible-test only for the newest supported version."""
    sessions = tomllib.loads(CONFIG.read_text(encoding="utf-8"))["sessions"]
    return [
        "lint",
        "ansible-lint",
        "docs-check",
        "extra-checks",
        "build-import-check",
        f"ansible-test-sanity-{sessions['ansible_test_sanity']['max_version']}",
        f"ansible-test-units-{sessions['ansible_test_units']['max_version']}",
    ]


antsibull_nox.load_antsibull_nox_toml()

nox.options.default_venv_backend = "uv|virtualenv"
nox.options.sessions = default_sessions()

if __name__ == "__main__":
    sys.argv[1:1] = ["--noxfile", __file__]
    nox.main()
