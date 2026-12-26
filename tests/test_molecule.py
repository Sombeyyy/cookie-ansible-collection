"""Tests for the optional Molecule setup that need no containers."""

import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import yaml
from conftest import add_demo_role, git, run_nox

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


@pytest.mark.parametrize("host", ["ssh://root:secret@server.example", "tcp://192.0.2.1:2375"])
def test_remote_docker_host_is_refused(bake, monkeypatch, host):
    monkeypatch.setenv("DOCKER_HOST", host)

    result = run_nox(bake(), "-e", "molecule")

    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "DOCKER_HOST points to a remote Docker daemon" in output
    assert "privileged" in output
    assert "secret" not in output
    assert "uv pip install" not in output


@pytest.mark.parametrize("host", ["", "unix:///run/user/1000/docker.sock"])
def test_local_docker_host_is_accepted(bake, monkeypatch, host):
    monkeypatch.setenv("DOCKER_HOST", host)

    result = run_nox(bake(), "-e", "molecule")

    assert result.returncode == 0, result.stdout + result.stderr


@pytest.fixture
def galaxy_server():
    """Local server that stands for a private Galaxy server and records the tokens sent to it."""
    tokens = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            tokens.append(self.headers.get("Authorization"))
            self.send_error(404)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        yield f"http://127.0.0.1:{server.server_port}/", tokens
        server.shutdown()
        thread.join()


@pytest.fixture
def temporary_home(tmp_path, monkeypatch):
    """Replace the home directory, but keep the caches of uv."""
    for variable, command in (("UV_CACHE_DIR", "cache"), ("UV_PYTHON_INSTALL_DIR", "python")):
        directory = subprocess.run(
            ["uv", command, "dir"], check=True, capture_output=True, encoding="utf-8"
        )
        monkeypatch.setenv(variable, directory.stdout.strip())
    for variable in ("ANSIBLE_CONFIG", "ANSIBLE_HOME", "ANSIBLE_GALAXY_TOKEN_PATH"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    home = tmp_path / "home"
    (home / ".ansible").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    return home


@pytest.mark.parametrize("token_variable", [False, True])
def test_installation_uses_the_galaxy_settings_of_the_user(
    bake, monkeypatch, temporary_home, galaxy_server, token_variable
):
    url, tokens = galaxy_server
    (temporary_home / ".ansible.cfg").write_text(f"[galaxy]\nserver = {url}\n", encoding="utf-8")
    token_file = temporary_home / ".ansible" / "galaxy_token"
    token_file.write_text("token: default-token\n", encoding="utf-8")
    expected = "Token default-token"
    if token_variable:
        other = temporary_home / "other_token"
        other.write_text("token: chosen-token\n", encoding="utf-8")
        monkeypatch.setenv("ANSIBLE_GALAXY_TOKEN_PATH", str(other))
        expected = "Token chosen-token"
    project = bake(namespace="acme", name="web")
    add_demo_role(project)

    result = run_nox(project, "-e", "molecule", "--", "debian13")

    # The server has no collections, so the session ends before any container starts.
    assert result.returncode != 0, result.stdout + result.stderr
    assert set(tokens) == {expected}
