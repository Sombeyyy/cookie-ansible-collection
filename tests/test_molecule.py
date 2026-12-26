"""Tests for the optional Molecule setup that need no containers."""

import pytest
import yaml
from conftest import git, run_nox

DISTROS = ("debian12", "debian13", "ubuntu2404", "ubuntu2604", "rockylinux9", "rockylinux10")


def test_molecule_is_optional(bake):
    assert (bake(use_molecule="yes") / "extensions/molecule/config.yml").exists()
    project = bake(use_molecule="no", name="other")
    assert not (project / "extensions").exists()
    assert "- molecule" not in run_nox(project, "--list").stdout


def test_regeneration_without_molecule_keeps_own_scenarios(bake):
    scenario = bake() / "extensions/molecule/mine/molecule.yml"
    scenario.parent.mkdir()
    scenario.touch()

    bake(use_molecule="no", overwrite=True)

    assert scenario.exists()
    assert not (scenario.parent.parent / "config.yml").exists()


def test_molecule_is_not_a_default_session(bake):
    listing = run_nox(bake(), "--list").stdout
    assert "- molecule" in listing


def test_config_names_are_unique_per_collection_scenario_and_distro(bake):
    text = (bake(namespace="acme", name="web") / "extensions/molecule/config.yml").read_text(
        "utf-8"
    )
    [platform] = yaml.safe_load(text)["platforms"]
    for part in ("acme-web-", "${MOLECULE_SCENARIO_NAME}", "${MOLECULE_DISTRO:-debian13}"):
        assert part in platform["name"]


def test_without_scenarios_succeeds(bake):
    project = bake()

    result = run_nox(project, "-e", "molecule")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "No Molecule scenarios found" in result.stdout + result.stderr
    assert git(project, "status", "--porcelain") == ""


@pytest.mark.parametrize("args", [["arch"], ["debian13", "arch"]])
def test_unknown_distro_fails(bake, args):
    result = run_nox(bake(), "-e", "molecule", "--", *args)

    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "Unknown distro: arch" in output
    assert ", ".join(DISTROS) in output
