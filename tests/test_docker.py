"""Run the checks of a generated collection for real."""

import os
import subprocess

import pytest
from conftest import git, run_nox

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


@pytest.mark.parametrize("min_version", ["2.20", "2.22"])
def test_development_dependencies_resolve(bake, min_version):
    # ansible-core 2.22 needs Python 3.13, the development tools also run on 3.12.
    project = bake(min_ansible_version=min_version)
    env = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}

    result = subprocess.run(
        ["uv", "lock"], check=False, cwd=project, env=env, capture_output=True, encoding="utf-8"
    )

    assert result.returncode == 0, result.stderr
