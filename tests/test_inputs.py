"""Tests for the template inputs and their validation."""

import json
from pathlib import Path

import pytest
from cookiecutter.exceptions import FailedHookException

COOKIECUTTER_JSON = Path(__file__).resolve().parent.parent / "cookiecutter.json"


@pytest.mark.parametrize("field", ["namespace", "name"])
@pytest.mark.parametrize("value", ["Acme", "1acme", "_acme", "ac__me", "ac-me", "", "class"])
def test_invalid_identifier_is_rejected(bake, output_dir, field, value):
    with pytest.raises(FailedHookException):
        bake(**{field: value})
    assert list(output_dir.iterdir()) == []


@pytest.mark.parametrize(
    "context",
    [
        {"publish_to_galaxy": "yes", "ci": "none"},
        {"publish_to_galaxy": "yes", "license": "None"},
    ],
)
def test_invalid_combination_is_rejected(bake, output_dir, context):
    with pytest.raises(FailedHookException):
        bake(**context)
    assert list(output_dir.iterdir()) == []


@pytest.mark.parametrize("field", ["description", "author_name", "author_email", "repository_url"])
@pytest.mark.parametrize("character", ["\n", "\t", "\x00", "\x7f", "\x85"])
def test_control_characters_are_rejected(bake, output_dir, capfd, field, character):
    with pytest.raises(FailedHookException):
        bake(**{field: f"a{character}b"})
    assert list(output_dir.iterdir()) == []
    assert f"ERROR: {field} must not contain control characters" in capfd.readouterr().err


def test_all_errors_are_reported_together(bake, capfd):
    with pytest.raises(FailedHookException):
        bake(namespace="Acme", name="class", publish_to_galaxy="yes", ci="none")
    errors = [line for line in capfd.readouterr().err.splitlines() if line.startswith("ERROR: ")]
    assert len(errors) == 3
    assert "namespace" in errors[0]
    assert "name" in errors[1]
    assert "publish_to_galaxy" in errors[2]


def test_valid_input_creates_project_directory(bake, output_dir):
    project = bake(namespace="my_org", name="tools2")
    assert project == output_dir / "my_org.tools2"
    assert (project / "README.md").read_text(encoding="utf-8").startswith("# my_org.tools2\n")


def test_special_characters_do_not_break_hooks(bake):
    assert bake(author_name='Jörg "JJ" O\'Neil', description=r'a: b \ # "c"').is_dir()


def test_defaults():
    data = json.loads(COOKIECUTTER_JSON.read_text(encoding="utf-8"))
    assert data["license"] == [
        "GPL-3.0-or-later",
        "MIT",
        "BSD-3-Clause",
        "Apache-2.0",
        "MPL-2.0",
        "LGPL-3.0-or-later",
        "AGPL-3.0-or-later",
        "None",
    ]
    assert data["min_ansible_version"] == data["_ansible_versions"] == ["2.20", "2.21", "2.22"]
    assert data["use_molecule"][0] == "yes" and data["publish_to_galaxy"][0] == "no"
    assert data["ci"] == ["GitHub Actions", "none"]


def test_every_public_variable_has_a_prompt():
    data = json.loads(COOKIECUTTER_JSON.read_text(encoding="utf-8"))
    public = {key for key in data if not key.startswith("_")}
    assert set(data["__prompts__"]) == public
