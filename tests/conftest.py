"""Shared fixtures for the template tests."""

from collections.abc import Callable
from pathlib import Path

import pytest
from cookiecutter import config
from cookiecutter.main import cookiecutter

TEMPLATE_DIR = Path(__file__).resolve().parent.parent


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

    Keyword arguments override the defaults of cookiecutter.json.
    """
    # default_config=True ignores the user's cookiecutterrc, but still points
    # at the home directory for replay data and cloned templates.
    monkeypatch.setitem(config.DEFAULT_CONFIG, "replay_dir", str(tmp_path / "replay"))
    monkeypatch.setitem(config.DEFAULT_CONFIG, "cookiecutters_dir", str(tmp_path / "templates"))

    def _bake(**context: str) -> Path:
        return Path(
            cookiecutter(
                str(TEMPLATE_DIR),
                no_input=True,
                default_config=True,
                extra_context=context,
                output_dir=str(output_dir),
            )
        )

    return _bake
