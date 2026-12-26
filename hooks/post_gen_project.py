"""Clean up the generated project and put it under version control."""

import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

# tojson turns every value into a safe Python string literal.
# fmt: off
LICENSE = {{ cookiecutter.license | tojson }}  # noqa: F821
MIN_ANSIBLE_VERSION = {{ cookiecutter.min_ansible_version | tojson }}  # noqa: F821
USE_MOLECULE = {{ cookiecutter.use_molecule | tojson }}  # noqa: F821
CI = {{ cookiecutter.ci | tojson }}  # noqa: F821
# fmt: on

LICENSES = (
    "GPL-3.0-or-later",
    "MIT",
    "BSD-3-Clause",
    "Apache-2.0",
    "MPL-2.0",
    "LGPL-3.0-or-later",
    "AGPL-3.0-or-later",
)
CACHE_DIRECTORIES = {".pytest_cache", ".ruff_cache", "__pycache__"}
# Environments and git data, which a regenerated project may already hold.
KEPT_DIRECTORIES = {".git", ".nox", ".venv"}
INIT_COMMANDS = (
    ("git", "init", "-b", "main"),
    ("git", "add", "-A"),
    ("git", "commit", "-m", "chore: initial collection scaffold"),
)


def remove_unselected() -> None:
    """Delete the files that belong to options the user did not choose."""
    unselected = [Path("licenses", f"{name}.txt") for name in LICENSES if name != LICENSE]
    # A GPL collection needs no exceptions from the GPL header check of ansible-test.
    if LICENSE == "GPL-3.0-or-later":
        unselected.append(Path("scripts", "update_sanity_ignore.py"))
    if USE_MOLECULE == "no":
        molecule = Path("extensions", "molecule")
        unselected += [molecule / "config.yml", molecule / "requirements.yml"]
    if CI == "none":
        github = Path(".github")
        unselected += [github / "workflows" / name for name in ("ci.yml", "release.yml")]
        unselected.append(github / "dependabot.yml")
    for path in unselected:
        path.unlink()
    # On regeneration these directories can hold files of the user.
    # A directory comes before the one that contains it.
    for name in ("scripts", "extensions/molecule", "extensions", ".github/workflows", ".github"):
        directory = Path(name)
        if directory.is_dir() and not any(directory.iterdir()):
            directory.rmdir()


def install_license() -> None:
    """Move the chosen license text to LICENSE and drop the empty licenses directory."""
    directory = Path("licenses")
    if LICENSE != "None":
        (directory / f"{LICENSE}.txt").replace("LICENSE")
    # On regeneration the directory can hold files of the user.
    if not any(directory.iterdir()):
        directory.rmdir()


def require_newer_python() -> None:
    """Raise the Python requirement if the oldest supported ansible-core needs it."""
    # Set here: ruff reads the template's pyproject.toml and rejects Jinja in this value.
    if MIN_ANSIBLE_VERSION != "2.22":
        return
    path = Path("pyproject.toml")
    text = path.read_text(encoding="utf-8")
    path.write_text(
        text.replace('requires-python = ">=3.12"', 'requires-python = ">=3.13"', 1),
        encoding="utf-8",
    )


def remove_caches() -> None:
    """Delete the caches that were copied along from the template directory."""
    for directory, names, _ in os.walk("."):
        for name in CACHE_DIRECTORIES.intersection(names):
            path = Path(directory, name)
            # A link is the user's own setup, and rmtree refuses to follow it.
            if not path.is_symlink():
                shutil.rmtree(path)
        # Changing the list in place keeps os.walk out of these directories.
        names[:] = [name for name in names if name not in CACHE_DIRECTORIES | KEPT_DIRECTORIES]


def repository_independent_environment() -> dict[str, str]:
    """Return the environment without the variables that point git at a repository.

    Inherited GIT_* variables, for example from a git hook, would redirect the
    commands to another repository.
    """
    result = subprocess.run(
        ("git", "rev-parse", "--local-env-vars"),
        check=True,
        capture_output=True,
        encoding="utf-8",
    )
    location = set(result.stdout.split())
    return {key: value for key, value in os.environ.items() if key not in location}


def init_repository() -> None:
    """Create a repository with one commit, or explain how to do it by hand."""
    # A .git directory of its own means the project is being regenerated, and
    # committing would sweep up whatever the user has not committed yet.
    if Path(".git").exists():
        print(
            "NOTICE: Skipped the git setup: the project directory is an existing git repository.",
            file=sys.stderr,
        )
        return
    try:
        env = repository_independent_environment()
        for command in INIT_COMMANDS:
            subprocess.run(command, check=True, env=env, stdout=subprocess.DEVNULL)
    except (OSError, subprocess.CalledProcessError) as error:
        steps = "".join(f"\n  {shlex.join(command)}" for command in INIT_COMMANDS)
        print(
            f"WARNING: The git repository was not set up: {error}\n"
            f"Fix the problem and run these commands in the project directory:{steps}",
            file=sys.stderr,
        )


def main() -> None:
    """Run all steps in order."""
    remove_unselected()
    install_license()
    require_newer_python()
    remove_caches()
    init_repository()


if __name__ == "__main__":
    main()
