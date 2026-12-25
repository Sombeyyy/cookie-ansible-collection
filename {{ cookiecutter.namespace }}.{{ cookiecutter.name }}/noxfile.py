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
# Only collections with another license than the GPL ship this script.
SANITY_IGNORE = Path(__file__).parent / "scripts" / "update_sanity_ignore.py"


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


def add_sanity_ignore_session() -> None:
    """Add the session sanity-ignore and run it before every ansible-test sanity session."""

    @nox.session(name="sanity-ignore", venv_backend="none")
    def sanity_ignore(session: nox.Session) -> None:
        """Maintain the GPL license exceptions; in CI, only check them."""
        check = ["--check"] if antsibull_nox.IN_CI else []
        session.run(sys.executable, str(SANITY_IGNORE), *check)

    for name, function in nox.registry.get().items():
        if name.startswith("ansible-test-sanity-"):
            function.requires = [*function.requires, "sanity-ignore"]


antsibull_nox.load_antsibull_nox_toml()

nox.options.default_venv_backend = "uv|virtualenv"
nox.options.sessions = default_sessions()

if SANITY_IGNORE.exists():
    add_sanity_ignore_session()
    nox.options.sessions.insert(0, "sanity-ignore")

if __name__ == "__main__":
    sys.argv[1:1] = ["--noxfile", __file__]
    nox.main()
