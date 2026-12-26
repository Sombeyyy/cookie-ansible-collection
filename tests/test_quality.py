"""Tests for the linting, test and build configuration of the generated collection."""

import ast
import re
import subprocess

import pytest
import tomllib
import yaml
from conftest import TEMPLATE_DIR, add_module, git, run_nox, tracked_files

YAML_DOTFILES = (".ansible-lint", ".yamllint", ".yamllint-plugins")


@pytest.mark.parametrize("min_version", ["2.20", "2.21", "2.22"])
def test_supported_versions(bake, min_version):
    text = (bake(min_ansible_version=min_version) / "antsibull-nox.toml").read_text("utf-8")
    sessions = tomllib.loads(text)["sessions"]
    for name in ("ansible_test_sanity", "ansible_test_units"):
        versions = (sessions[name]["min_version"], sessions[name]["max_version"])
        assert versions == (min_version, "2.22")


@pytest.mark.parametrize("license_, expected", [("MIT", True), ("None", False)])
def test_galaxy_importer_needs_license(bake, license_, expected):
    cfg = tomllib.loads((bake(license=license_) / "antsibull-nox.toml").read_text("utf-8"))
    assert cfg["sessions"]["build_import_check"]["run_galaxy_importer"] is expected


@pytest.mark.parametrize("license_, skipped", [("MIT", False), ("None", True)])
def test_ansible_lint_license_rule(bake, license_, skipped):
    cfg = yaml.safe_load((bake(license=license_) / ".ansible-lint").read_text("utf-8"))
    assert cfg["profile"] == "production"
    assert ("galaxy[no-license]" in cfg.get("skip_list", [])) is skipped


@pytest.mark.parametrize("min_version", ["2.20", "2.22"])
def test_ansible_lint_accepts_supported_versions(bake, min_version):
    project = bake(min_ansible_version=min_version)
    cfg = yaml.safe_load((project / ".ansible-lint").read_text("utf-8"))
    assert cfg["supported_ansible_also"] == ["2.20.", "2.21.", "2.22."]


def test_all_config_files_parse(bake):
    author = 'Jürgen "JJ" O\\Brien: 🚀'
    email = "juergen@example.com"
    description = 'Say "hi": back\\slash, ümlaut 🎉 # not a comment'
    project = bake(author_name=author, author_email=email, description=description)

    parsed = {}
    for path in tracked_files(project):
        if path.suffix in (".yml", ".yaml") or path.name in YAML_DOTFILES:
            parsed[path.name] = yaml.safe_load(path.read_text("utf-8"))
        elif path.suffix == ".toml":
            parsed[path.name] = tomllib.loads(path.read_text("utf-8"))
        elif path.suffix == ".py":
            parsed[path.name] = ast.parse(path.read_text("utf-8"))

    expected = {"antsibull-nox.toml", "noxfile.py", "pyproject.toml", ".pre-commit-config.yaml"}
    assert expected.union(YAML_DOTFILES) <= parsed.keys()
    metadata = parsed["pyproject.toml"]["project"]
    assert metadata["authors"] == [{"name": author, "email": email}]
    assert metadata["description"] == description


def test_project_name_is_valid_with_trailing_underscore(bake):
    project = bake(namespace="acme_", name="tools_")
    metadata = tomllib.loads((project / "pyproject.toml").read_text("utf-8"))["project"]
    assert re.fullmatch(r"[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?", metadata["name"])


@pytest.mark.parametrize(
    "path, excluded",
    [
        ("LICENSE", True),
        ("CHANGELOG.md", True),
        ("changelogs/changelog.yaml", True),
        ("changelogs/config.yaml", False),
        ("README.md", False),
    ],
)
def test_pre_commit_leaves_generated_files_alone(bake, path, excluded):
    cfg = yaml.safe_load((bake() / ".pre-commit-config.yaml").read_text("utf-8"))
    assert bool(re.search(cfg["exclude"], path)) is excluded


def test_git_hooks_run_each_check_once(bake):
    project = bake()
    install = "uv run pre-commit install --hook-type pre-commit --hook-type commit-msg"
    assert install in (project / "README.md").read_text("utf-8")
    config = (project / ".pre-commit-config.yaml").read_text("utf-8")
    assert config.splitlines()[1] == f"# Set up with: {install}"
    subprocess.run(["pre-commit", "install"], cwd=project, check=True, capture_output=True)
    with (project / "README.md").open("a", encoding="utf-8") as readme:
        readme.write("\nMore.\n")
    git(project, "add", "README.md")

    def commit(message):
        return subprocess.run(
            ["git", "commit", "-m", message],
            cwd=project,
            check=False,
            capture_output=True,
            encoding="utf-8",
        )

    rejected = commit("add more")
    accepted = commit("docs: add more")

    assert rejected.returncode != 0 and "Conventional Commit" in rejected.stderr
    assert accepted.returncode == 0, accepted.stderr
    for hook in ("ruff check", "ruff format", "yamllint", "Conventional Commit"):
        assert accepted.stderr.count(f"\n{hook}.") + accepted.stderr.startswith(f"{hook}.") == 1


def test_template_pyproject_is_valid_toml_before_rendering():
    # ruff reads the file when it lints noxfile.py and the scripts inside the template.
    path = TEMPLATE_DIR / "{{ cookiecutter.namespace }}.{{ cookiecutter.name }}" / "pyproject.toml"
    assert "ruff" in tomllib.loads(path.read_text("utf-8"))["tool"]


@pytest.mark.parametrize("min_version", ["2.20", "2.22"])
def test_development_requirements(bake, min_version):
    project = bake(min_ansible_version=min_version)
    cfg = tomllib.loads((project / "pyproject.toml").read_text("utf-8"))
    # nox builds its environments with the Python of noxfile.py, ansible-core 2.22 needs 3.13.
    assert cfg["project"]["requires-python"] == ">=3.13"
    header = (project / "noxfile.py").read_text("utf-8").partition('# ///\n"""')[0]
    assert '# requires-python = ">=3.13"' in header.splitlines()
    assert "ansible-core>=2.20,<2.23" in cfg["dependency-groups"]["dev"]
    # galaxy.yml holds the version of the collection, which a release raises.
    assert cfg["project"]["version"] == "0"
    assert git(project, "status", "--porcelain") == ""


@pytest.mark.parametrize("directory", ["plugins/modules", "tests/unit/plugins/modules"])
def test_module_code_is_checked_for_the_python_of_managed_hosts(bake, directory):
    # ansible-core 2.20 runs modules with Python 3.9, far older than the development Python.
    project = bake()
    path = project / directory / "test_thing.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("match 1:\n    case _:\n        pass\n", encoding="utf-8")

    result = subprocess.run(
        ["ruff", "check", "--no-cache", "."],
        check=False,
        cwd=project,
        capture_output=True,
        encoding="utf-8",
    )

    assert result.returncode != 0
    assert "on Python 3.9" in result.stdout


def test_only_modules_may_have_a_shebang_without_being_executable(bake):
    project = bake()
    for directory in ("modules", "modules/cloud", "module_utils", "filter"):
        path = project / "plugins" / directory / "thing.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('#!/usr/bin/python\n"""Docs."""\n', encoding="utf-8")

    result = subprocess.run(
        ["ruff", "check", "--no-cache", "--output-format=concise", "."],
        check=False,
        cwd=project,
        capture_output=True,
        encoding="utf-8",
    )

    reported = {line.split(":")[0] for line in result.stdout.splitlines() if "EXE001" in line}
    assert reported == {"plugins/module_utils/thing.py", "plugins/filter/thing.py"}


def test_yaml_in_plugins_follows_the_project_rules(bake):
    project = bake(license="MIT")
    module = add_module(project)
    # Allowed by .yamllint, but rejected by the yamllint defaults for braces, comments
    # (one space before "#") and comments-indentation; no document start either.
    example = "    name: World\n    options: { name: a } # one space\n      # misindented\n"
    octal = "    mode: 0644\n"
    text = module.read_text(encoding="utf-8")
    module.write_text(text.replace("    name: World\n", example + octal), encoding="utf-8")

    result = run_nox(project, "-e", "yamllint")

    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "octal-values" in output
    for rule in ("braces", "comments", "comments-indentation", "document-start"):
        assert f"({rule})" not in output
