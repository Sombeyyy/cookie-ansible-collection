"""Shared fixtures for the template tests."""

import os
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
from cookiecutter import config
from cookiecutter.main import cookiecutter

TEMPLATE_DIR = Path(__file__).resolve().parent.parent


def git(path: Path, *args: str) -> str:
    """Run git in a directory and return its output without surrounding whitespace."""
    result = subprocess.run(
        ["git", *args], cwd=path, check=True, capture_output=True, encoding="utf-8"
    )
    return result.stdout.strip()


def run_nox(project: Path, *args: str) -> subprocess.CompletedProcess:
    """Run the nox sessions of a generated project as on a developer machine."""
    env = {k: v for k, v in os.environ.items() if k not in ("CI", "TF_BUILD", "VIRTUAL_ENV")}
    return subprocess.run(
        ["uv", "run", "noxfile.py", *args],
        check=False,
        cwd=project,
        env=env,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )


def tracked_files(path: Path) -> list[Path]:
    """Return all files that git tracks in a repository."""
    return [path / name for name in git(path, "ls-files", "-z").split("\0") if name]


@pytest.fixture(autouse=True)
def git_identity(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace the developer's git configuration with a fixed test identity."""
    gitconfig = tmp_path_factory.mktemp("git") / "gitconfig"
    gitconfig.write_text(
        "[user]\n\tname = Test User\n\temail = test@example.com\n[init]\n\tdefaultBranch = main\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.delenv(f"GIT_{role}_NAME", raising=False)
        monkeypatch.delenv(f"GIT_{role}_EMAIL", raising=False)


@pytest.fixture
def no_git_identity(git_identity: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Configure git so that it has no identity and may not guess one."""
    gitconfig = tmp_path / "gitconfig-without-identity"
    gitconfig.write_text("[user]\n\tuseConfigOnly = true\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))
    monkeypatch.delenv("EMAIL", raising=False)


@pytest.fixture
def output_dir(tmp_path: Path) -> Path:
    """Empty directory that receives the generated project."""
    path = tmp_path / "output"
    path.mkdir()
    return path


@pytest.fixture
def bake(
    output_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[..., Path]:
    """Generate a project from the template and return its path.

    Keyword arguments override the defaults of cookiecutter.json. overwrite
    regenerates into an existing directory, like `cookiecutter -f`.
    """
    # default_config=True ignores the user's cookiecutterrc, but still points
    # at the home directory for replay data and cloned templates.
    monkeypatch.setitem(config.DEFAULT_CONFIG, "replay_dir", str(tmp_path / "replay"))
    monkeypatch.setitem(config.DEFAULT_CONFIG, "cookiecutters_dir", str(tmp_path / "templates"))

    def _bake(*, overwrite: bool = False, **context: str) -> Path:
        return Path(
            cookiecutter(
                str(TEMPLATE_DIR),
                no_input=True,
                default_config=True,
                extra_context=context,
                output_dir=str(output_dir),
                overwrite_if_exists=overwrite,
            )
        )

    return _bake
