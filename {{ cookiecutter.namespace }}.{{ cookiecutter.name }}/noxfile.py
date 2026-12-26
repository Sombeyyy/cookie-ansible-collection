# /// script
# requires-python = ">=3.11"
# dependencies = ["nox", "antsibull-nox==1.11.2"]
# ///
"""Lint, test and build this collection: uv run noxfile.py"""

import hashlib
import os
import sys
import tomllib
from pathlib import Path

import antsibull_nox
import nox

CONFIG = Path(__file__).with_name("antsibull-nox.toml")
# Only collections with another license than the GPL ship this script.
SANITY_IGNORE = Path(__file__).parent / "scripts" / "update_sanity_ignore.py"
# Only collections generated with Molecule have this directory.
MOLECULE = Path(__file__).parent / "extensions" / "molecule"
MOLECULE_REQUIREMENTS = ("molecule==26.12.0", "molecule-plugins[docker]==26.11.0")
# The systemd images geerlingguy/docker-<distro>-ansible.
DISTROS = ("debian12", "debian13", "ubuntu2404", "ubuntu2604", "rockylinux9", "rockylinux10")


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


def ansible_core_requirement() -> str:
    """Return the ansible-core versions that antsibull-nox.toml supports."""
    versions = tomllib.loads(CONFIG.read_text(encoding="utf-8"))["sessions"]["ansible_test_sanity"]
    major, minor = versions["max_version"].split(".")
    return f"ansible-core>={versions['min_version']},<{major}.{int(minor) + 1}"


def molecule_environment(tmp: Path) -> dict[str, str]:
    """Return an environment that keeps Ansible and Molecule out of the home directory."""
    home = tmp / "home"
    home.mkdir(exist_ok=True)
    checkout = hashlib.sha256(str(MOLECULE).encode()).hexdigest()[:8]
    return {
        # Molecule's playbooks also write to ~/.ansible_async, which only HOME moves.
        "HOME": str(home),
        "ANSIBLE_HOME": str(home / ".ansible"),
        "ANSIBLE_COLLECTIONS_PATH": str(tmp / "collections"),
        # The docker command line client still needs the settings of the user.
        "DOCKER_CONFIG": os.environ.get("DOCKER_CONFIG", str(Path.home() / ".docker")),
        "MOLECULE_CHECKOUT": f"-{checkout}",
    }


def molecule(session: nox.Session) -> None:
    """Test the roles in Docker containers, on all distros or on those after "--"."""
    distros = list(dict.fromkeys(session.posargs)) or list(DISTROS)
    unknown = [distro for distro in distros if distro not in DISTROS]
    if unknown:
        session.error(f"Unknown distro: {', '.join(unknown)}. Choose from: {', '.join(DISTROS)}")
    if not any(MOLECULE.glob("*/molecule.yml")):
        session.log("No Molecule scenarios found in extensions/molecule.")
        return

    session.install(*MOLECULE_REQUIREMENTS, ansible_core_requirement())
    tmp = Path(session.create_tmp()).resolve()
    env = molecule_environment(tmp)
    install = ["ansible-galaxy", "collection", "install", "--force"]
    install += ["-p", str(tmp / "collections")]
    session.run(*install, "-r", str(MOLECULE / "requirements.yml"), env=env)
    session.run(*install, ".", env=env)

    # From here, Molecule finds the scenarios in molecule/*/molecule.yml.
    session.chdir(MOLECULE.parent)
    failed = []
    for distro in distros:
        try:
            session.run(
                "molecule",
                f"--base-config={MOLECULE / 'config.yml'}",
                "test",
                "--all",
                env={**env, "MOLECULE_DISTRO": distro},
            )
        except nox.command.CommandFailed:
            failed.append(distro)
    if failed:
        session.error(f"Molecule failed on: {', '.join(failed)}")


antsibull_nox.load_antsibull_nox_toml()

nox.options.default_venv_backend = "uv|virtualenv"
nox.options.sessions = default_sessions()

if SANITY_IGNORE.exists():
    add_sanity_ignore_session()
    nox.options.sessions.insert(0, "sanity-ignore")

if MOLECULE.is_dir():
    nox.session(molecule)

if __name__ == "__main__":
    sys.argv[1:1] = ["--noxfile", __file__]
    nox.main()
