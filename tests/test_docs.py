"""Tests for the documentation and the CI of the template repository."""

import json
import re
import subprocess

import pytest
import yaml
from conftest import TEMPLATE_DIR, git

PROJECT_DIR = "{{ cookiecutter.namespace }}.{{ cookiecutter.name }}"
CONTEXT = json.loads((TEMPLATE_DIR / "cookiecutter.json").read_text("utf-8"))


def headings(text):
    """Return the Markdown headings outside of code blocks."""
    prose = re.sub(r"^```.*?^```$", "", text, flags=re.MULTILINE | re.DOTALL)
    return re.findall(r"^#{1,4} (.+)$", prose, flags=re.MULTILINE)


@pytest.mark.parametrize(
    "options",
    [
        {"license": "GPL-3.0-or-later", "publish_to_galaxy": "yes"},
        {"license": "MIT", "use_molecule": "no"},
        {"license": "MIT", "ci": "none"},
        {"license": "None", "ci": "none", "use_molecule": "no"},
        {"license": "Apache-2.0", "min_ansible_version": "2.22"},
    ],
    ids=["gpl-galaxy", "no-molecule", "no-ci", "all-off", "newest-only"],
)
def test_collection_readme_matches_selection(bake, options):
    selected = {key: value[0] for key, value in CONTEXT.items() if isinstance(value, list)}
    selected |= options
    text = (bake(namespace="acme", name="web", **options) / "README.md").read_text("utf-8")
    titles = headings(text)
    molecule = selected["use_molecule"] == "yes"
    ci = selected["ci"] != "none"
    galaxy = selected["publish_to_galaxy"] == "yes"
    gpl = selected["license"] == "GPL-3.0-or-later"

    assert titles[0] == "acme.web"
    for command in ("uv sync", "uv run noxfile.py", "-e release", "version_added"):
        assert command in text
    assert ("Molecule tests" in titles) is molecule
    assert ("-e molecule" in text) is molecule
    assert ("Continuous integration" in titles) is ci
    assert ("Dependabot" in text) is ci
    assert ("dist/" in text) is not ci
    assert ("Ansible Galaxy" in titles) is galaxy
    assert ("GALAXY_API_KEY" in text) is galaxy
    assert ("GPL header exceptions" in titles) is not gpl
    assert ("sanity-ignore" in text) is not gpl
    assert ("No license is granted" in text) is (selected["license"] == "None")
    # The Python that uv chooses is new enough for every ansible-core version.
    assert "--python" not in text
    # The release relies on the remote, so the first push comes before it.
    first_push = text.partition("\n## Release\n")[0]
    url = "https://github.com/acme/acme.web"
    assert f"git remote add origin {url}\ngit push -u origin main\n" in first_push
    assert "git revert" in text
    # Nothing may be left over from the conditions.
    assert not re.search(r"{[{%#]|[%#]}|\n\n\n| \n", text)
    assert text.endswith("\n") and not text.endswith("\n\n")


def test_template_readme_documents_every_input():
    readme = (TEMPLATE_DIR / "README.md").read_text("utf-8")
    public = [key for key in CONTEXT if not key.startswith("_")]
    assert [key for key in public if f"| `{key}` |" not in readme] == []
    choices = [
        choice for key in public if isinstance(CONTEXT[key], list) for choice in CONTEXT[key]
    ]
    assert [choice for choice in choices if f"`{choice}`" not in readme] == []


def test_supported_versions_in_docs():
    versions = CONTEXT["_ansible_versions"]
    major, newest = versions[-1].split(".")
    # The upper bound of requirements names the version after the newest one.
    listed = [*versions, f"{major}.{int(newest) + 1}"]
    pattern = re.compile(rf"(?<![\d.])({'|'.join(map(re.escape, listed))})(?!\d)")
    files = git(TEMPLATE_DIR, "ls-files", "-z").split("\0")
    containing = [
        name.replace(PROJECT_DIR, "TPL")
        for name in files
        if name
        and name not in ("CLAUDE.md", "uv.lock")
        and "/licenses/" not in name
        and pattern.search((TEMPLATE_DIR / name).read_text("utf-8"))
    ]
    guide = (TEMPLATE_DIR / "CLAUDE.md").read_text("utf-8")
    # Only the list counts: other sections name some of these files too.
    section = guide.partition("\n## New ansible-core version\n")[2].partition("\n## ")[0]

    assert "cookiecutter.json" in containing
    assert [name for name in containing if f"`{name}`" not in section] == []


def test_no_internal_artifacts_in_docs():
    for name in ("CLAUDE.md", "README.md", f"{PROJECT_DIR}/README.md"):
        text = (TEMPLATE_DIR / name).read_text("utf-8").lower()
        assert not re.search(r"superpowers|subagent|docs/|\bplan\b|\bspec\b", text), name


def workflow_files(directory):
    return sorted((directory / ".github/workflows").glob("*.yml"))


def action_versions(directory):
    """Return the versions of every action that the workflows of a repository use."""
    versions = {}
    for path in workflow_files(directory):
        for job in yaml.safe_load(path.read_text("utf-8"))["jobs"].values():
            for step in [job, *job.get("steps", [])]:
                if "uses" in step:
                    action, _, version = step["uses"].partition("@")
                    versions.setdefault(action, set()).add(version)
    return versions


def test_template_ci_uses_the_same_actions_as_collections(bake):
    own = action_versions(TEMPLATE_DIR)
    shipped = action_versions(bake(publish_to_galaxy="yes"))

    assert own
    assert {action: shipped.get(action) for action in own} == own


def test_template_ci():
    [path] = workflow_files(TEMPLATE_DIR)
    content = yaml.safe_load(path.read_text("utf-8"))
    python = (TEMPLATE_DIR / ".python-version").read_text("utf-8").strip()

    assert content["permissions"] == {"contents": "read"}
    assert content["concurrency"]["cancel-in-progress"] is True
    assert set(content["jobs"]) == {"fast", "docker"}
    commands = {}
    for name, job in content["jobs"].items():
        assert "permissions" not in job
        steps = {step["uses"].partition("@")[0]: step for step in job["steps"] if "uses" in step}
        assert steps["actions/checkout"]["with"]["persist-credentials"] is False
        assert steps["astral-sh/setup-uv"]["with"]["python-version"] == python
        commands[name] = [step["run"] for step in job["steps"] if "run" in step]
    assert commands["fast"] == [
        "uv run ruff check .",
        "uv run ruff format --check .",
        "uv run pytest -n auto",
    ]
    assert commands["docker"] == ["uv run pytest -m docker"]


def test_template_workflows_pass_actionlint():
    result = subprocess.run(
        ["actionlint"], cwd=TEMPLATE_DIR, check=False, capture_output=True, encoding="utf-8"
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_pre_commit_runs_linters_only_before_the_commit():
    path = TEMPLATE_DIR / ".pre-commit-config.yaml"
    assert yaml.safe_load(path.read_text("utf-8"))["default_stages"] == ["pre-commit"]


def test_template_dependabot_matches_the_shipped_one():
    own, shipped = (
        yaml.safe_load((directory / ".github/dependabot.yml").read_text("utf-8"))
        for directory in (TEMPLATE_DIR, TEMPLATE_DIR / PROJECT_DIR)
    )
    assert own == shipped
