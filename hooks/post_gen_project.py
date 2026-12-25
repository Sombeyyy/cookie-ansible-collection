"""Clean up the generated project and put it under version control."""

import os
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


def init_repository() -> None:
    """Create a repository with one commit, or explain how to do it by hand."""
    # Inherited GIT_* variables, for example from a git hook, would redirect
    # the commands to another repository.
    location = {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"}
    env = {key: value for key, value in os.environ.items() if key not in location}
    try:
        for command in INIT_COMMANDS:
            subprocess.run(command, check=True, env=env, stdout=subprocess.DEVNULL)
    except (OSError, subprocess.CalledProcessError) as error:
        print(
            f"WARNING: The git repository was not set up: {error}\n"
            "Fix the problem and run these commands in the project directory:\n"
            "  git init -b main\n"
            "  git add -A\n"
            '  git commit -m "chore: initial collection scaffold"',
            file=sys.stderr,
        )


def main() -> None:
    """Run all steps in order."""
    remove_unselected()
    init_repository()


if __name__ == "__main__":
    main()
