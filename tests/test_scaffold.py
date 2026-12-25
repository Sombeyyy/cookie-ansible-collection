"""Tests for the files and the git repository of a generated collection."""

import subprocess
import tarfile

import pytest
import yaml
from conftest import git, tracked_files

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
    for command in ("git init -b main", "git add -A", f'git commit -m "{COMMIT_SUBJECT}"'):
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
