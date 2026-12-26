"""Run the checks of a generated collection for real."""

import os
import re
import subprocess

import pytest
from conftest import (
    add_demo_role,
    add_module,
    add_unit_test,
    git,
    home_modification_times,
    run_nox,
)

pytestmark = pytest.mark.docker


@pytest.mark.parametrize("license_", ["GPL-3.0-or-later", "None"])
def test_empty_collection_passes_default_checks(bake, license_):
    project = bake(license=license_)

    result = run_nox(project)

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    for session in ("ansible-test-sanity-2.22", "ansible-test-units-2.22"):
        assert f"Session {session} was successful" in output
    # Formatters must not change shipped files, and all leftovers must be ignored.
    assert git(project, "status", "--porcelain") == ""


@pytest.fixture
def mit_collection(bake):
    """MIT collection with a module and its unit test."""

    def _bake(**context):
        project = bake(license="MIT", namespace="acme", name="web", **context)
        add_module(project)
        add_unit_test(project)
        return project

    return _bake


def test_mit_collection_with_module_passes(mit_collection):
    result = run_nox(mit_collection())

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert output.index("Running session sanity-ignore") < output.index(
        "Running session ansible-test-sanity-2.22"
    )
    assert "1 passed" in output


def test_mit_collection_passes_with_older_versions(mit_collection):
    project = mit_collection(min_ansible_version="2.20")
    sessions = [
        f"ansible-test-{kind}-{version}"
        for kind in ("sanity", "units")
        for version in ("2.20", "2.21")
    ]

    result = run_nox(project, "-e", *sessions)

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    for session in sessions:
        assert f"Session {session} was successful" in output
    assert "1 passed" in output


@pytest.mark.parametrize("min_version", ["2.20", "2.22"])
def test_development_dependencies_resolve(bake, min_version):
    project = bake(min_ansible_version=min_version)
    env = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}

    result = subprocess.run(
        ["uv", "lock"], check=False, cwd=project, env=env, capture_output=True, encoding="utf-8"
    )

    assert result.returncode == 0, result.stderr


def molecule_containers():
    """Return the names of the containers that Molecule tests of acme.web left behind."""
    result = subprocess.run(
        ["docker", "ps", "-a", "--filter", "name=^acme-web-", "--format", "{{.Names}}"],
        check=True,
        capture_output=True,
        encoding="utf-8",
    )
    return result.stdout.split()


@pytest.mark.parametrize("distro", ["debian13", "rockylinux10"])
def test_role_runs(bake, distro):
    project = bake(namespace="acme", name="web")
    add_demo_role(project)
    status = git(project, "status", "--porcelain")
    home = home_modification_times()

    result = run_nox(project, "-e", "molecule", "--", distro)

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "idempotence" in output.lower()
    assert git(project, "status", "--porcelain") == status
    assert molecule_containers() == []
    assert home_modification_times() == home


def test_failing_distro_does_not_stop_the_others(bake):
    project = bake(namespace="acme", name="web")
    add_demo_role(project)
    with (project / "roles/demo/tasks/main.yml").open("a", encoding="utf-8") as tasks:
        tasks.write(
            "\n- name: Fail on Debian\n  ansible.builtin.fail:\n"
            "  when: ansible_facts['distribution'] == 'Debian'\n"
        )

    result = run_nox(project, "-e", "molecule", "--", "debian13", "rockylinux10")

    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "Molecule failed on: debian13/demo (" in output
    assert "acme-web-demo-rockylinux10-" in output
    assert molecule_containers() == []


def test_failing_scenario_does_not_hide_later_ones(bake, monkeypatch):
    # Molecule words its log lines differently on a terminal with colors.
    monkeypatch.setenv("NO_COLOR", "1")
    project = bake(namespace="acme", name="web")
    add_demo_role(project)
    # Sorts before "demo", so it runs first.
    broken = project / "extensions/molecule/broken"
    broken.mkdir()
    (broken / "molecule.yml").touch()
    (broken / "converge.yml").write_text(
        "---\n- name: Converge\n  hosts: all\n  tasks:\n"
        "    - name: Fail\n      ansible.builtin.fail:\n",
        encoding="utf-8",
    )

    result = run_nox(project, "-e", "molecule", "--", "debian13")

    output = re.sub(r"\x1b\[[0-9;]*m", "", result.stdout + result.stderr)
    assert result.returncode != 0, output
    assert "[broken > converge] Executed: Failed" in output
    assert "[demo > idempotence] Executed: Successful" in output
    assert "Molecule failed on: debian13/broken (" in output
    assert molecule_containers() == []


def test_release_runs_the_checks_and_tags(bake):
    project = bake(namespace="acme", name="web")
    git(project, "commit", "--allow-empty", "-m", "feat: add something")

    result = run_nox(project, "-e", "release", "--", "--yes")

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "Session ansible-test-sanity-2.22 was successful" in output
    assert "git push --atomic origin main 0.1.0" in output
    assert git(project, "describe") == "0.1.0"
    assert git(project, "status", "--porcelain") == ""

    # The release has rewritten the changelog files, which CI checks from then on.
    result = run_nox(project, ci=True)

    assert result.returncode == 0, result.stdout + result.stderr
    git(project, "commit", "--allow-empty", "-m", "fix: repair something")

    result = run_nox(project, "-e", "release", "--", "--yes")

    assert result.returncode == 0, result.stdout + result.stderr
    assert git(project, "describe") == "0.1.1"
    assert git(project, "status", "--porcelain") == ""
