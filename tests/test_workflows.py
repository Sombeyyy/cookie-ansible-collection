"""Tests for the GitHub Actions workflows of a generated collection.

GitHub itself is not available here. The tests run the shell steps of the workflows
with the same commands, a local Galaxy server and a stand-in for the GitHub CLI.
"""

import ast
import json
import os
import re
import shutil
import subprocess
import tarfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import yaml
from conftest import add_module, git, run_nox
from test_release_flow import commit, release

PINNED = re.compile(r"\./\S+|[^@\s]+@v?\d+\.\d+\.\d+")
FRAGMENT = "changelogs/fragments/all.yml"
NOTES_COMMAND = 'antsibull-changelog generate --output notes.md --only-latest "$GITHUB_REF_NAME"'


def workflow(project, name):
    return yaml.safe_load((project / ".github/workflows" / name).read_text("utf-8"))


def step_running(job, text):
    """Return the only step of a job whose script contains the text."""
    [step] = [step for step in job["steps"] if text in step.get("run", "")]
    return step


def run_step(step, cwd, **env):
    """Run the script of a step the way GitHub does; expressions in env are left out."""
    inherited = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}
    own = {k: str(v) for k, v in step.get("env", {}).items() if "${{" not in str(v)}
    return subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        cwd=cwd,
        env={**inherited, **own, **env},
        check=False,
        capture_output=True,
        encoding="utf-8",
    )


@pytest.fixture
def project(bake):
    return bake(namespace="acme", name="web")


def test_ci_is_optional(bake):
    assert (bake() / ".github/workflows/ci.yml").exists()
    project = bake(ci="none", name="other")
    assert not (project / ".github").exists()
    assert git(project, "status", "--porcelain") == ""


def test_regeneration_without_ci_keeps_own_workflows(bake):
    own = bake() / ".github/workflows/own.yml"
    own.write_text("---\n", encoding="utf-8")

    bake(ci="none", overwrite=True)

    assert [p.name for p in (own.parent.parent).rglob("*") if p.is_file()] == ["own.yml"]


@pytest.mark.parametrize("publish", ["no", "yes"])
def test_actions_are_pinned(bake, publish):
    project = bake(publish_to_galaxy=publish)
    used = []
    for name in ("ci.yml", "release.yml"):
        for job in workflow(project, name)["jobs"].values():
            used += [step["uses"] for step in [job, *job.get("steps", [])] if "uses" in step]
    assert used
    assert [uses for uses in used if not PINNED.fullmatch(uses)] == []


def test_python_is_chosen_for_every_job(bake):
    # The default of the runner is too old for ansible-core 2.22.
    project = bake(publish_to_galaxy="yes")
    steps = [
        step
        for name in ("ci.yml", "release.yml")
        for job in workflow(project, name)["jobs"].values()
        for step in job.get("steps", [])
        if step.get("uses", "").startswith("astral-sh/setup-uv@")
    ]
    assert len(steps) == 4
    assert all(step["with"]["python-version"] == "3.14" for step in steps)


def test_minimal_permissions(bake):
    project = bake(publish_to_galaxy="yes")
    elevated = {}
    for name in ("ci.yml", "release.yml"):
        content = workflow(project, name)
        assert content["permissions"] == {"contents": "read"}
        elevated |= {
            job: content["jobs"][job]["permissions"]
            for job in content["jobs"]
            if "permissions" in content["jobs"][job]
        }
    assert elevated == {"github-release": {"contents": "write"}}


def test_checkouts_keep_no_credentials(bake):
    project = bake()
    checkouts = [
        step
        for name in ("ci.yml", "release.yml")
        for job in workflow(project, name)["jobs"].values()
        for step in job.get("steps", [])
        if step.get("uses", "").startswith("actions/checkout@")
    ]
    assert checkouts
    assert all(step["with"]["persist-credentials"] is False for step in checkouts)


@pytest.mark.parametrize("license_, ignore", [("MIT", True), ("GPL-3.0-or-later", False)])
def test_checks_job(bake, license_, ignore):
    job = workflow(bake(license=license_), "ci.yml")["jobs"]["checks"]
    command = step_running(job, "noxfile.py")["run"].split()
    sessions = ["lint", "ansible-lint", "docs-check", "extra-checks", "build-import-check"]
    sessions += ["sanity-ignore"] if ignore else []
    assert command == ["uv", "run", "noxfile.py", "-e", *sessions]
    assert "continue-on-error" not in json.dumps(job)


def test_ansible_test_uses_the_reusable_workflow(project):
    job = workflow(project, "ci.yml")["jobs"]["ansible-test"]
    assert job == {
        "name": "ansible-test",
        "uses": "ansible-community/antsibull-nox/.github/workflows/reusable-nox-matrix.yml@1.11.2",
    }


def test_molecule_matrix(bake):
    project = bake()
    tree = ast.parse((project / "noxfile.py").read_text("utf-8"))
    [distros] = [
        ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "DISTROS"
    ]
    job = workflow(project, "ci.yml")["jobs"]["molecule"]
    assert job["strategy"] == {"fail-fast": False, "matrix": {"distro": list(distros)}}
    step = step_running(job, "molecule")
    assert step["env"] == {"DISTRO": "${{ matrix.distro }}"}
    assert step["run"] == 'uv run noxfile.py -e molecule -- "$DISTRO"'

    without = bake(use_molecule="no", name="other")
    assert "molecule" not in workflow(without, "ci.yml")["jobs"]


def test_galaxy_job(bake):
    project = bake(publish_to_galaxy="yes")
    jobs = workflow(project, "release.yml")["jobs"]
    assert jobs["galaxy"]["needs"] == "github-release"
    step = step_running(jobs["galaxy"], "publish")
    assert step["env"]["ANSIBLE_GALAXY_SERVER_RELEASE_TOKEN"] == "${{ secrets.GALAXY_API_KEY }}"
    assert "TOKEN" not in step["run"].partition("ansible-galaxy")[2]
    text = (project / ".github/workflows/release.yml").read_text("utf-8")
    assert text.count("secrets.") == 1

    without = bake(publish_to_galaxy="no", name="other")
    assert "galaxy" not in workflow(without, "release.yml")["jobs"]
    assert "GALAXY_API_KEY" not in (without / ".github/workflows/release.yml").read_text("utf-8")


@pytest.mark.parametrize("use_molecule", ["yes", "no"])
def test_expressions_survive_rendering(bake, use_molecule):
    project = bake(use_molecule=use_molecule, publish_to_galaxy="yes")
    ci = (project / ".github/workflows/ci.yml").read_text("utf-8")
    assert ("${{ matrix.distro }}" in ci) is (use_molecule == "yes")
    assert "ci-${{ github.workflow }}-" in ci
    for path in (project / ".github").rglob("*.yml"):
        text = path.read_text("utf-8")
        assert not re.search(r"{%|raw|endif", text), path
        assert text.startswith("---\n") and text.endswith("\n") and "\n\n\n" not in text, path


def test_concurrency_never_blocks_a_release(project):
    concurrency = workflow(project, "ci.yml")["concurrency"]
    # github.workflow is the name of the caller when release.yml calls ci.yml.
    assert concurrency == {
        "group": "ci-${{ github.workflow }}-"
        "${{ github.ref_type == 'tag' && github.run_id || github.ref }}",
        "cancel-in-progress": True,
    }
    assert "concurrency" not in workflow(project, "release.yml")


def test_triggers(project):
    assert workflow(project, "ci.yml")["on"] == {
        "push": {"branches": ["main"]},
        "pull_request": None,
        "workflow_call": None,
    }


def test_release_trigger(project):
    content = workflow(project, "release.yml")
    assert content["on"] == {"push": {"tags": ["[0-9]+.[0-9]+.[0-9]+"]}}
    first, job = next(iter(content["jobs"].items()))
    assert job["uses"] == "./.github/workflows/ci.yml"
    assert content["jobs"]["build"]["needs"] == first
    assert content["jobs"]["github-release"]["needs"] == "build"


def test_dependabot(project):
    content = yaml.safe_load((project / ".github/dependabot.yml").read_text("utf-8"))
    assert content == {
        "version": 2,
        "updates": [
            {
                "package-ecosystem": "github-actions",
                "directory": "/",
                "schedule": {"interval": "monthly"},
                # Dependabot adds the colon; "chore" commits stay out of the changelog.
                "commit-message": {"prefix": "chore"},
            }
        ],
    }


@pytest.mark.parametrize("license_", ["GPL-3.0-or-later", "MIT"])
@pytest.mark.parametrize("publish", ["no", "yes"])
@pytest.mark.parametrize("use_molecule", ["yes", "no"])
def test_actionlint(bake, use_molecule, publish, license_):
    project = bake(use_molecule=use_molecule, publish_to_galaxy=publish, license=license_)

    result = subprocess.run(
        ["actionlint"], cwd=project, check=False, capture_output=True, encoding="utf-8"
    )

    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("license_", ["GPL-3.0-or-later", "MIT"])
def test_workflows_pass_the_lint_sessions(bake, license_):
    project = bake(license=license_, publish_to_galaxy="yes")

    result = run_nox(project, "-e", "lint", "extra-checks", ci=True)

    assert result.returncode == 0, result.stdout + result.stderr


def test_archive_has_no_workflows(project, tmp_path):
    subprocess.run(
        ["ansible-galaxy", "collection", "build", "--output-path", str(tmp_path)],
        cwd=project,
        check=True,
    )
    with tarfile.open(tmp_path / "acme-web-0.1.0.tar.gz") as archive:
        assert [name for name in archive.getnames() if ".github" in name] == []


@pytest.fixture
def released(project):
    """Collection with two local releases."""
    commit(project, "feat: add the first thing")
    assert release(project) == 0
    commit(project, "fix: repair the second thing")
    assert release(project) == 0
    assert git(project, "describe") == "0.1.1"
    return project


def test_released_collection_passes_the_lint_sessions(released):
    # A release rewrites changelogs/changelog.yaml; CI lints it afterwards.
    config = yaml.safe_load((released / "changelogs/config.yaml").read_text("utf-8"))
    sections = ["release_summary", "trivial", *(name for name, _ in config["sections"])]
    fragment = {name: [f"Entry of the section {name}."] for name in sections}
    fragment["release_summary"] = "Everything at once."
    module = add_module(released)
    text = module.read_text("utf-8")
    module.write_text(text.replace("version_added: 0.1.0", 'version_added: "0.2.0"'), "utf-8")
    commit(released, "feat: add all kinds of changes", {FRAGMENT: yaml.safe_dump(fragment)})
    assert release(released, "--version", "0.2.0") == 0
    changelog = yaml.safe_load((released / "changelogs/changelog.yaml").read_text("utf-8"))
    latest = changelog["releases"]["0.2.0"]
    assert set(latest["changes"]) == set(sections) - {"trivial"} and latest["modules"]

    result = run_nox(released, "-e", "lint", "ansible-lint", ci=True)

    assert result.returncode == 0, result.stdout + result.stderr


@pytest.fixture
def github_cli(tmp_path, monkeypatch):
    """Put a stand-in for gh on the PATH; it records its calls and knows one release at most."""
    calls = tmp_path / "gh-calls"
    directory = tmp_path / "bin"
    directory.mkdir()
    script = directory / "gh"
    script.write_text(
        "#!/bin/sh\n"
        f'echo "$@" >> "{calls}"\n'
        f'if [ "$2" = view ]; then test -e "{tmp_path}/release-exists"; fi\n',
        encoding="utf-8",
    )
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{directory}{os.pathsep}{os.environ['PATH']}")

    def read_calls():
        lines = calls.read_text("utf-8").splitlines() if calls.exists() else []
        calls.unlink(missing_ok=True)
        return lines

    return read_calls


def run_steps(project, job):
    """Return the steps of a release job that run a script."""
    steps = workflow(project, "release.yml")["jobs"][job]["steps"]
    return [step for step in steps if "run" in step]


def artifact_steps(job, action):
    """Return the settings of the artifact steps of a job, by artifact name."""
    used = (step for step in job["steps"] if step.get("uses", "").startswith(f"actions/{action}@"))
    return {step["with"]["name"]: step["with"] for step in used}


def hand_over(project, directory):
    """Copy what the build job uploads to where the release job downloads it."""
    jobs = workflow(project, "release.yml")["jobs"]
    uploads = artifact_steps(jobs["build"], "upload-artifact")
    for name, download in artifact_steps(jobs["github-release"], "download-artifact").items():
        target = directory / download.get("path", ".")
        target.mkdir(parents=True, exist_ok=True)
        for path in project.glob(uploads[name]["path"]):
            shutil.copy(path, target)


def test_release_notes_only_latest(released):
    job = workflow(released, "release.yml")["jobs"]["build"]
    step = step_running(job, NOTES_COMMAND)

    result = run_step(step, released, GITHUB_REF_NAME="0.1.1")

    assert result.returncode == 0, result.stdout + result.stderr
    notes = (released / "notes.md").read_text("utf-8")
    assert "repair the second thing" in notes
    assert "add the first thing" not in notes and "0.1.0" not in notes


def test_release_jobs_create_the_release_and_can_run_again(released, github_cli, tmp_path):
    archive = "dist/acme-web-0.1.1.tar.gz"
    for step in run_steps(released, "build"):
        result = run_step(step, released, GITHUB_REF_NAME="0.1.1")
        assert result.returncode == 0, result.stdout + result.stderr
    assert github_cli() == []
    with tarfile.open(released / archive) as built:
        assert "notes.md" not in built.getnames()

    # The release job has no checkout, only the artifacts.
    workspace = tmp_path / "workspace"
    hand_over(released, workspace)
    [publish] = run_steps(released, "github-release")
    result = run_step(publish, workspace, GITHUB_REF_NAME="0.1.1")

    assert result.returncode == 0, result.stdout + result.stderr
    assert github_cli() == [
        "release view 0.1.1",
        f"release create 0.1.1 {archive} --verify-tag --title 0.1.1 --notes-file notes.md",
    ]
    assert (workspace / archive).read_bytes() == (released / archive).read_bytes()
    assert (workspace / "notes.md").read_text("utf-8") == (released / "notes.md").read_text("utf-8")

    (tmp_path / "release-exists").touch()
    result = run_step(publish, workspace, GITHUB_REF_NAME="0.1.1")

    assert result.returncode == 0, result.stdout + result.stderr
    assert github_cli() == [
        "release view 0.1.1",
        f"release upload 0.1.1 {archive} --clobber",
        "release edit 0.1.1 --draft=false --title 0.1.1 --notes-file notes.md",
    ]


@pytest.mark.parametrize("publish", ["no", "yes"])
def test_job_with_write_access_only_runs_gh(bake, publish):
    job = workflow(bake(publish_to_galaxy=publish), "release.yml")["jobs"]["github-release"]

    assert job["permissions"] == {"contents": "write"}
    actions = [step["uses"].partition("@")[0] for step in job["steps"] if "uses" in step]
    assert actions == ["actions/download-artifact"] * 2
    [step] = [step for step in job["steps"] if "run" in step]
    # Without a checkout, gh cannot tell the repository from the directory.
    assert step["env"]["GH_REPO"] == "${{ github.repository }}"
    commands = {line.split()[0] for line in step["run"].splitlines() if line.strip()}
    assert commands <= {"#", "if", "gh", "else", "fi"}


@pytest.mark.parametrize("publish", ["no", "yes"])
def test_release_jobs_share_one_archive(bake, publish):
    jobs = workflow(bake(publish_to_galaxy=publish), "release.yml")["jobs"]
    uploads = artifact_steps(jobs["build"], "upload-artifact")

    assert {name: upload["path"] for name, upload in uploads.items()} == {
        "collection": "dist/*.tar.gz",
        "release-notes": "notes.md",
    }
    for upload in uploads.values():
        # "Re-run all jobs" builds and uploads again.
        assert upload["if-no-files-found"] == "error" and upload["overwrite"] is True
    for name, job in jobs.items():
        if name in ("github-release", "galaxy"):
            downloads = artifact_steps(job, "download-artifact")
            assert downloads["collection"]["path"] == "dist"
            assert set(downloads) <= set(uploads)
    assert "ansible-galaxy collection build" not in json.dumps(
        [job for name, job in jobs.items() if name != "build"]
    )


def test_wrong_tag_stops_the_release(project):
    step = run_steps(project, "build")[0]

    result = run_step(step, project, GITHUB_REF_NAME="1.2.3")

    assert result.returncode != 0
    assert "::error::The tag 1.2.3 does not match the version 0.1.0 in galaxy.yml." in result.stdout


@pytest.fixture
def galaxy_server():
    """Local Galaxy server that accepts an upload and records the tokens sent to it."""
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def reply(self, content):
            body = json.dumps(content).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if "imports" in self.path:
                self.reply({"state": "completed", "finished_at": "now", "messages": []})
            else:
                self.reply({"available_versions": {"v3": "v3/"}})

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            requests.append(self.headers["Authorization"])
            self.reply({"task": "/api/v3/imports/collections/1234/"})

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        yield f"http://127.0.0.1:{server.server_port}/", requests
        server.shutdown()
        thread.join()


@pytest.mark.parametrize("token", ["secret-token", ""])
def test_publish_step(bake, tmp_path, monkeypatch, galaxy_server, token):
    url, requests = galaxy_server
    project = bake(publish_to_galaxy="yes", namespace="acme", name="web")
    subprocess.run(
        ["ansible-galaxy", "collection", "build", "--output-path", "dist"],
        cwd=project,
        check=True,
    )
    install, step = run_steps(project, "galaxy")
    # Packages are installed before the step that holds the token.
    assert "env" not in install and "install" not in step["run"]
    github_path = tmp_path / "github-path"
    result = run_step(
        install,
        project,
        UV_TOOL_DIR=str(tmp_path / "tools"),
        UV_TOOL_BIN_DIR=str(tmp_path / "tool-bin"),
        GITHUB_PATH=str(github_path),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert github_path.read_text("utf-8").split() == [str(tmp_path / "tool-bin")]
    monkeypatch.setenv("PATH", f"{tmp_path / 'tool-bin'}{os.pathsep}{os.environ['PATH']}")
    assert step["env"]["ANSIBLE_GALAXY_SERVER_RELEASE_URL"] == "https://galaxy.ansible.com/"
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    step["env"]["ANSIBLE_GALAXY_SERVER_RELEASE_URL"] = url

    result = run_step(
        step,
        project,
        ANSIBLE_GALAXY_SERVER_RELEASE_TOKEN=token,
        ANSIBLE_HOME=str(tmp_path / "ansible"),
    )

    output = result.stdout + result.stderr
    assert "secret-token" not in output
    if token:
        assert result.returncode == 0, output
        assert requests == ["Token secret-token"]
    else:
        assert result.returncode != 0
        assert "The repository secret GALAXY_API_KEY is not set." in output
        assert requests == []
