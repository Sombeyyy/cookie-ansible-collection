"""Clean up the generated project and put it under version control."""

import os
import shlex
import subprocess
import sys
from pathlib import Path

INIT_COMMANDS = (
    ("git", "init", "-b", "main"),
    ("git", "add", "-A"),
    ("git", "commit", "-m", "chore: initial collection scaffold"),
)


def remove_unselected() -> None:
    """Delete the files that belong to options the user did not choose."""
    unselected: list[str] = []
    for path in unselected:
        Path(path).unlink()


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
    init_repository()


if __name__ == "__main__":
    main()
