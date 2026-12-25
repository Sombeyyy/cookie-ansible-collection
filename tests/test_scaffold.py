"""Tests for the files and the git repository of a generated collection."""

import os
import shlex
import shutil
import subprocess
import tarfile

import conftest
import pytest
import yaml
from conftest import TEMPLATE_DIR, git, tracked_files

COMMIT_SUBJECT = "chore: initial collection scaffold"


def test_galaxy_metadata(bake):
    p = bake(
        namespace="acme",
        name="web",
        author_name='Jörg "JJ" O\'Neil',
        author_email="j@example.com",
        description=r'a: b \ # "c"',
    )
    g = yaml.safe_load((p / "galaxy.yml").read_text(encoding="utf-8"))
    assert p.name == "acme.web"
    assert (g["namespace"], g["name"], g["version"]) == ("acme", "web", "0.1.0")
    assert g["authors"] == ['Jörg "JJ" O\'Neil <j@example.com>']
    assert g["description"] == r'a: b \ # "c"'
    assert g["tags"] == ["infrastructure"]
    assert g["readme"] == "README.md"
    assert g["repository"] == "https://github.com/acme/acme.web"


def test_metadata_keeps_unicode_and_quoting(bake, tmp_path):
    author = 'Jörg "JJ" O\'Neil 🚀 \\o/'
    description = r'a: b \ # "c" Ünïcode 🚀 \n \" end\\'
    url = r'https://example.com/ü?q="a\b"&r=<🚀>'
    p = bake(
        namespace="acme",
        name="web",
        author_name=author,
        author_email="j@example.com",
        description=description,
        repository_url=url,
    )
    text = (p / "galaxy.yml").read_text(encoding="utf-8")
    g = yaml.safe_load(text)
    assert g["authors"] == [f"{author} <j@example.com>"]
    assert g["description"] == description
    assert g["repository"] == url
    assert "🚀" in text and "\\u" not in text
    subprocess.run(
        ["ansible-galaxy", "collection", "build", "--output-path", str(tmp_path)],
        cwd=p,
        check=True,
    )


@pytest.mark.parametrize("version", ["2.20", "2.21", "2.22"])
def test_requires_ansible(bake, version):
    path = bake(min_ansible_version=version) / "meta/runtime.yml"
    r = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert r["requires_ansible"] == f">={version}.0"


def test_changelog_setup(bake):
    p = bake(namespace="acme", name="web")
    config = yaml.safe_load((p / "changelogs/config.yaml").read_text(encoding="utf-8"))
    assert config["output"] == [{"file": "CHANGELOG.md", "format": "md"}]
    assert config["keep_fragments"] is False
    assert config["use_fqcn"] is True
    assert config["title"] == "acme.web"
    changes = yaml.safe_load((p / "changelogs/changelog.yaml").read_text(encoding="utf-8"))
    assert changes == {"ancestor": None, "releases": {}}
    subprocess.run(["antsibull-changelog", "lint"], cwd=p, check=True)


def test_repository_has_single_clean_commit(bake):
    p = bake()
    assert git(p, "log", "--format=%s") == COMMIT_SUBJECT
    assert git(p, "branch", "--show-current") == "main"
    assert git(p, "status", "--porcelain") == ""


def test_no_unwanted_content(bake):
    p = bake()
    assert not list(p.rglob("CLAUDE.md"))
    assert "superpowers" not in (p / ".gitignore").read_text(encoding="utf-8")
    for f in tracked_files(p):
        text = f.read_text(encoding="utf-8")
        assert "cookiecutter" not in text and "{%" not in text, f


def test_missing_git_identity_keeps_project(bake, no_git_identity, capfd):
    p = bake()
    assert (p / "galaxy.yml").exists()
    error = capfd.readouterr().err
    commit = shlex.join(["git", "commit", "-m", COMMIT_SUBJECT])
    for command in ("git init -b main", "git add -A", commit):
        assert command in error


def test_missing_git_keeps_project(bake, monkeypatch, tmp_path, capfd):
    monkeypatch.setenv("PATH", str(tmp_path))
    p = bake()
    assert (p / "galaxy.yml").exists()
    assert "git commit" in capfd.readouterr().err


def test_inside_existing_repository(bake, output_dir):
    git(output_dir, "init", "-b", "main")
    p = bake()
    assert git(p, "rev-parse", "--show-toplevel") == str(p)
    assert git(output_dir, "rev-list", "--all") == ""


def test_inherited_git_environment_is_ignored(bake, tmp_path, monkeypatch):
    outer = tmp_path / "outer"
    outer.mkdir()
    git(outer, "init", "-b", "main")
    with monkeypatch.context() as environment:
        environment.setenv("GIT_DIR", str(outer / ".git"))
        environment.setenv("GIT_INDEX_FILE", str(outer / ".git/index"))
        environment.setenv("GIT_WORK_TREE", str(outer))
        p = bake()
    assert git(p, "log", "--format=%s") == COMMIT_SUBJECT
    assert git(outer, "rev-list", "--all") == ""


def test_redirecting_git_variables_are_dropped(bake, tmp_path, monkeypatch):
    elsewhere = tmp_path / "elsewhere"
    with monkeypatch.context() as environment:
        environment.setenv("GIT_OBJECT_DIRECTORY", str(elsewhere / "objects"))
        environment.setenv("GIT_COMMON_DIR", str(elsewhere / "common"))
        p = bake()
    assert git(p, "log", "--format=%s") == COMMIT_SUBJECT
    assert not elsewhere.exists()


def test_git_identity_variables_are_kept(bake, monkeypatch):
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Env Author")
    p = bake()
    assert git(p, "log", "--format=%an") == "Env Author"


def test_failing_environment_query_keeps_project(bake, monkeypatch, tmp_path, capfd):
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_git = fake_bin / "git"
    fake_git.write_text(
        '#!/bin/sh\n[ "$1" = rev-parse ] && exit 1\n'
        f'exec {shlex.quote(shutil.which("git"))} "$@"\n',
        encoding="utf-8",
    )
    fake_git.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake_bin}{os.pathsep}{os.environ['PATH']}")
    p = bake()
    assert (p / "galaxy.yml").exists()
    assert not (p / ".git").exists()
    assert "WARNING" in capfd.readouterr().err


def test_regeneration_leaves_repository_untouched(bake, capfd):
    p = bake()
    (p / "work_in_progress.txt").write_text("unfinished\n", encoding="utf-8")
    capfd.readouterr()
    bake(overwrite=True, description="Changed")
    assert git(p, "log", "--format=%s") == COMMIT_SUBJECT
    assert git(p, "diff", "--cached", "--name-only") == ""
    assert "?? work_in_progress.txt" in git(p, "status", "--porcelain")
    assert "existing git repository" in capfd.readouterr().err


def test_build_ignores_only_own_artifacts(bake, tmp_path):
    p = bake(namespace="acme", name="web")
    shipped = ["roles/app/files/payload.tar.gz", "extensions/eda/rulebooks/demo.yml"]
    ignored = ["acme-web-0.0.9.tar.gz", "extensions/molecule/default/molecule.yml"]
    for name in shipped + ignored:
        (p / name).parent.mkdir(parents=True, exist_ok=True)
        (p / name).write_text("content\n", encoding="utf-8")
    subprocess.run(
        ["ansible-galaxy", "collection", "build", "--output-path", str(tmp_path)],
        cwd=p,
        check=True,
    )
    with tarfile.open(tmp_path / "acme-web-0.1.0.tar.gz") as t:
        names = t.getnames()
    assert set(shipped) <= set(names)
    assert not set(ignored) & set(names)
    assert "extensions/molecule" not in names


def test_collection_builds(bake, tmp_path):
    subprocess.run(
        ["ansible-galaxy", "collection", "build", "--output-path", str(tmp_path)],
        cwd=bake(namespace="acme", name="web"),
        check=True,
    )
    with tarfile.open(tmp_path / "acme-web-0.1.0.tar.gz") as t:
        names = t.getnames()
    assert "plugins/README.md" in names
    assert "changelogs/changelog.yaml" in names
    excluded = (".git", "scripts", "tests", "changelogs/fragments")
    assert not [n for n in names if n.startswith(excluded)]
    assert not [n for n in names if n.endswith(".gitkeep")]


CACHE_FILES = (
    ".ruff_cache/x",
    ".pytest_cache/x",
    "__pycache__/x.pyc",
    "scripts/__pycache__/x.pyc",
)


def plant(root, *names):
    for name in names:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(b"\0cache")


@pytest.fixture
def template_with_caches(tmp_path, monkeypatch):
    """Make bake use a copy of the template that holds local caches."""
    copy = tmp_path / "template"
    project_dir = "{{ cookiecutter.namespace }}.{{ cookiecutter.name }}"
    for name in ("hooks", project_dir):
        shutil.copytree(TEMPLATE_DIR / name, copy / name)
    shutil.copy(TEMPLATE_DIR / "cookiecutter.json", copy)
    plant(copy / project_dir, *CACHE_FILES)
    monkeypatch.setattr(conftest, "TEMPLATE_DIR", copy)


def test_template_caches_are_not_generated(template_with_caches, bake):
    project = bake()

    caches = {".ruff_cache", ".pytest_cache", "__pycache__"}
    assert not [p for p in project.rglob("*") if p.name in caches]


def test_regeneration_keeps_environments(bake):
    project = bake()
    kept = (".venv/lib/__pycache__/x.pyc", ".nox/lint/.ruff_cache/x", ".git/__pycache__/x")
    plant(project, *kept)

    bake(overwrite=True)

    assert all((project / name).exists() for name in kept)


def test_cache_symlinks_are_left_alone(bake, tmp_path):
    project = bake()
    plant(tmp_path, "shared/x")
    (project / ".ruff_cache").symlink_to(tmp_path / "shared", target_is_directory=True)

    bake(overwrite=True)

    assert (project / ".ruff_cache").is_symlink()
    assert (tmp_path / "shared/x").exists()
