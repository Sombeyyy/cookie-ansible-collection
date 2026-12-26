"""Tests for the release command of a generated collection, with real git and antsibull."""

import importlib.util
import os
import pty
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import time

import pytest
import yaml
from conftest import git


def load_script(project):
    """Import the release script of a generated project without writing a bytecode cache."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sys, "dont_write_bytecode", True)
        # The script imports its sibling, which has to be the one of the same project.
        for name in ("release_logic", "release"):
            spec = importlib.util.spec_from_file_location(name, project / "scripts" / f"{name}.py")
            module = importlib.util.module_from_spec(spec)
            patch.setitem(sys.modules, name, module)
            spec.loader.exec_module(module)
    return module


def release(project, *args, script=None):
    """Run the release without the checks and without questions."""
    return (script or load_script(project)).main(["--skip-checks", "--yes", *args])


def commit(project, message, files=None):
    for name, content in (files or {}).items():
        path = project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")
    git(project, "add", "-A")
    git(project, "commit", "--allow-empty", "-m", message)


def module_source(name, version_added):
    return (
        "#!/usr/bin/python\n"
        'DOCUMENTATION = r"""\n---\n'
        f"module: {name}\n"
        f"short_description: Manage {name}\n"
        f"description: Manage {name}.\n"
        "author: Test (@test)\n"
        f"version_added: {version_added}\n"
        'options: {}\n"""\n'
    )


def role_spec():
    main = "    short_description: Set up web\n    version_added: 0.1.0\n"
    return f"---\nargument_specs:\n  main:\n{main}"


def unescape_md(text):
    """Return Markdown as it reads: without backslashes, and with bare links as their address."""
    return re.sub(r"\[([^\]\s]+)\]\(\1\)", r"\1", re.sub(r"\\(.)", r"\1", text))


def changelog(project):
    return unescape_md((project / "CHANGELOG.md").read_text(encoding="utf-8"))


def snapshot(project):
    """Return everything that a failed release must leave as it was."""
    names = git(project, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    return (
        git(project, "rev-parse", "HEAD"),
        git(project, "tag", "--list"),
        git(project, "status", "--porcelain", "--untracked-files=all"),
        {name: (project / name).read_bytes() for name in names.split("\0") if name},
    )


def write_hook(project, name, body):
    hook = project / ".git" / "hooks" / name
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    hook.chmod(0o755)


def terminal(monkeypatch, *answers):
    """Pretend to be a terminal at which the user gives these answers."""
    replies = iter(answers)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)

    def answer(prompt=""):
        print(prompt)
        reply = next(replies)
        if isinstance(reply, BaseException):
            raise reply
        return reply

    monkeypatch.setattr("builtins.input", answer)


@pytest.fixture
def project(bake):
    return bake(namespace="acme", name="web")


@pytest.fixture
def project_without_ci(bake):
    """Collection whose releases build the archive locally."""
    return bake(namespace="acme", name="web", ci="none")


def test_first_release(project):
    commit(project, "feat(web): add tls")
    commit(project, "fix: handle `a: b` # c")

    assert release(project) == 0

    assert git(project, "log", "-1", "--format=%s") == "chore(release): 0.1.0"
    assert git(project, "cat-file", "-t", "0.1.0") == "tag"
    text = changelog(project)
    assert "web - add tls" in text and "handle `a: b` # c" in text
    assert git(project, "status", "--porcelain", "--untracked-files=all") == ""
    assert not (project / "changelogs/.plugin-cache.yaml").exists()


@pytest.mark.parametrize(
    "text",
    [
        "handle `a: b` and ``literal`` text",
        "*emphasis* and **strong** stay",
        "keep trailing_ and __init__ and foo__",
        "accept <host> & <script>alert(1)</script>",
        "# not a heading",
        "- not a list",
        "1. not numbered",
        "keep [a link](http://example.com/a_b) as written",
        "|pipes| and [1]_ and .. note:: and ::",
        r"C:\temp\new and a \ backslash",
        "ümlaut and 🎉",
    ],
)
def test_commit_text_reads_the_same_in_the_changelog(project, text):
    commit(project, f"fix: {text}")

    assert release(project) == 0

    assert f"* {text}\n" in changelog(project)


def test_non_utf8_commit_message(project, capsys):
    # git commit would convert the message, so the commit object is written by hand.
    head = subprocess.run(
        ["git", "cat-file", "commit", "HEAD"], cwd=project, check=True, capture_output=True
    ).stdout
    headers = head.partition(b"\n\n")[0]
    parent = git(project, "rev-parse", "HEAD").encode()
    headers = re.sub(rb"(?m)^parent .*\n", b"", headers)
    headers = headers.replace(b"\n", b"\nparent " + parent + b"\n", 1)
    sha = subprocess.run(
        ["git", "hash-object", "-t", "commit", "-w", "--stdin"],
        cwd=project,
        input=headers + b"\n\nfix: caf\xe9\n",
        check=True,
        capture_output=True,
    ).stdout.decode()
    git(project, "reset", "--soft", sha.strip())

    assert release(project) == 0

    assert "caf\ufffd" in changelog(project)
    assert "caf\ufffd" in capsys.readouterr().out


def test_second_release_contains_only_new_changes(project):
    galaxy = project / "galaxy.yml"
    text = galaxy.read_text("utf-8").replace("version: 0.1.0", 'version: "0.1.0"  # keep me')
    commit(project, "feat: first", {"galaxy.yml": text})
    assert release(project) == 0
    commit(project, "fix: second")

    assert release(project) == 0

    assert git(project, "describe") == "0.1.1"
    assert galaxy.read_text("utf-8") == text.replace('"0.1.0"', '"0.1.1"')
    releases = yaml.safe_load((project / "changelogs/changelog.yaml").read_text("utf-8"))
    assert releases["releases"]["0.1.1"]["changes"] == {"bugfixes": ["second"]}


def test_manual_fragment_is_merged(project):
    assert release_first(project) == 0
    fragment = "changelogs/fragments/cve.yml"
    commit(project, "fix: cve", {fragment: "security_fixes:\n  - Close the hole.\n"})

    assert release(project) == 0

    assert "Security Fixes" in changelog(project)
    assert "Close the hole." in changelog(project)
    assert not (project / fragment).exists()
    assert git(project, "status", "--porcelain", "--untracked-files=all") == ""


def release_first(project):
    commit(project, "feat: first")
    return release(project)


@pytest.mark.parametrize(
    "fragment, version",
    [
        ("breaking_changes: [gone]", "0.2.0"),
        ("minor_changes: [new]", "0.2.0"),
        ("known_issues: [slow]", "0.1.1"),
        ("release_summary: Summary.", "0.1.1"),
    ],
)
def test_fragments_count_for_the_version(project, fragment, version):
    assert release_first(project) == 0
    commit(project, "docs: note", {"changelogs/fragments/note.yaml": f"{fragment}\n"})

    assert release(project) == 0

    assert git(project, "describe") == version


@pytest.mark.parametrize(
    "fragment",
    ["bugfixes: [unclosed", "bug_fixes: [typo]", "- no sections", "bugfixes: ['`broken']"],
)
def test_broken_fragment_stops_the_release(project, capsys, fragment):
    commit(project, "fix: x", {"changelogs/fragments/bad.yml": f"{fragment}\n"})
    before = snapshot(project)

    assert release(project) == 1

    assert "bad.yml" in capsys.readouterr().err
    assert snapshot(project) == before


def test_ignored_fragment_is_not_deleted(project, capsys):
    commit(project, "fix: x", {".gitignore": "changelogs/fragments/local.yml\n"})
    fragment = project / "changelogs/fragments/local.yml"
    fragment.parent.mkdir(exist_ok=True)
    fragment.write_text("bugfixes: [local]\n", encoding="utf-8")

    assert release(project) == 1

    assert "local.yml" in capsys.readouterr().err
    assert fragment.exists()


def test_existing_fragment_of_the_same_name_is_kept(project):
    name = "changelogs/fragments/0.1.0-commits.yml"
    commit(project, "fix: x", {name: "bugfixes: [mine]\n"})
    commit(project, "fix: y")
    before = snapshot(project)

    assert release(project) == 1

    assert snapshot(project) == before


def test_module_appears_once(project):
    commit(
        project,
        "feat: add the foo module",
        {"plugins/modules/foo.py": module_source("foo", "0.1.0")},
    )

    assert release(project) == 0

    text = changelog(project)
    assert "New Modules" in text and "acme.web.foo" in text
    assert "add the foo module" not in text


def test_version_added_mismatch_warns(project, capsys):
    commit(project, "feat: foo", {"plugins/modules/foo.py": module_source("foo", "9.9.0")})

    assert release(project) == 0

    output = capsys.readouterr().out
    assert "plugins/modules/foo.py" in output
    assert "9.9.0" in output and "0.1.0" in output
    assert "* foo\n" in changelog(project)


def test_yaml_argument_specs_warn(project, capsys):
    commit(project, "feat: role", {"roles/web/meta/argument_specs.yaml": role_spec()})

    assert release(project, "--dry-run") == 0

    output = capsys.readouterr().out
    assert "cannot list" in output and "argument_specs.yml" in output
    assert "version_added" not in output


def test_nonconventional_commit_warns(project, capsys):
    commit(project, "Fix stuff")
    commit(project, "fix: real")

    assert release(project) == 0

    assert "Fix stuff" in capsys.readouterr().out


@pytest.mark.parametrize("fragment", [None, "trivial: [tidy]\n"])
def test_nothing_to_release(project, capsys, fragment):
    if fragment:
        commit(project, "chore: tidy", {"changelogs/fragments/tidy.yml": fragment})
    before = snapshot(project)

    assert load_script(project).main([]) == 0

    assert "Nothing to release" in capsys.readouterr().out
    assert snapshot(project) == before


def test_dry_run_changes_nothing(project, capsys):
    commit(project, "fix: visible in the preview")
    script = load_script(project)
    script.CHECKS_COMMAND = ("false",)
    before = snapshot(project)

    assert script.main(["--dry-run"]) == 0

    output = capsys.readouterr().out
    assert "0.1.0" in output and "visible in the preview" in output
    assert snapshot(project) == before


@pytest.mark.parametrize(
    "state, message",
    [
        ("dirty", "not clean"),
        ("untracked", "not clean"),
        ("other_branch", "main"),
        ("detached", "main"),
        ("tag_exists", "already exists"),
        ("version_not_newer", "not higher"),
        ("version_invalid", "X.Y.Z"),
        ("no_repository", "git repository"),
        ("outer_repository", "top level"),
        ("unsafe_repository", "safe.directory"),
    ],
)
def test_preconditions(project, capsys, monkeypatch, state, message):
    commit(project, "fix: x")
    args = []
    if state == "dirty":
        with (project / "README.md").open("a", encoding="utf-8") as readme:
            readme.write("edit\n")
    elif state == "untracked":
        git(project, "config", "status.showUntrackedFiles", "no")
        (project / "new.txt").write_text("new", encoding="utf-8")
    elif state == "other_branch":
        git(project, "switch", "-c", "feature")
    elif state == "detached":
        git(project, "switch", "--detach")
    elif state == "tag_exists":
        # On another branch, so it is not the last release.
        git(project, "switch", "-c", "side")
        commit(project, "fix: side")
        git(project, "tag", "0.1.0")
        git(project, "switch", "main")
    elif state == "version_not_newer":
        git(project, "tag", "0.2.0")
        commit(project, "fix: y")
        args = ["--version", "0.1.5"]
    elif state == "version_invalid":
        args = ["--version", "v1.0.0"]
    elif state in ("no_repository", "outer_repository"):
        (project / ".git").rename(project.parent / "moved.git")
        if state == "outer_repository":
            git(project.parent, "init")
    elif state == "unsafe_repository":
        monkeypatch.setenv("GIT_TEST_ASSUME_DIFFERENT_OWNER", "1")
    script = load_script(project)
    # The version is validated before the checks run.
    script.CHECKS_COMMAND = ("sh", "-c", "exit 99")
    files = {path: path.read_bytes() for path in project.glob("*") if path.is_file()}

    assert script.main(["--yes", *args, *(["--skip-checks"] if not args else [])]) == 1

    output = capsys.readouterr()
    assert message in output.err
    assert "Nothing to release" not in output.out
    assert {path: path.read_bytes() for path in project.glob("*") if path.is_file()} == files


@pytest.mark.parametrize(
    "failure",
    [
        "declined",
        "end_of_input",
        "ctrl_c",
        "antsibull_fails",
        "commit_hook_fails",
        "tag_fails",
        "interrupt_after_commit",
        "interrupt_after_tag",
    ],
)
def test_failure_restores_state(project, monkeypatch, failure):
    fragment = "changelogs/fragments/mine.yml"
    commit(project, "fix: x", {fragment: "bugfixes: [mine]\n"})
    if failure == "antsibull_fails":
        commit(project, "chore: break", {"changelogs/changelog.yaml": "releases: [unclosed\n"})
    # An ignored file is never touched.
    ignored = project / "changelogs" / "__pycache__" / "keep"
    ignored.parent.mkdir()
    ignored.write_text("keep", encoding="utf-8")
    script = load_script(project)
    args = ["--skip-checks", "--yes"]
    if failure in ("declined", "end_of_input"):
        terminal(monkeypatch, "", "" if failure == "declined" else EOFError())
        args = ["--skip-checks"]
    elif failure == "ctrl_c":
        terminal(monkeypatch, KeyboardInterrupt())
        args = ["--skip-checks"]
    elif failure == "commit_hook_fails":
        write_hook(project, "pre-commit", "exit 1")
    elif failure == "tag_fails":
        git(project, "config", "tag.gpgSign", "true")
        git(project, "config", "gpg.program", "false")
    elif failure.startswith("interrupt_after"):
        name = "commit_release" if failure.endswith("commit") else "tag_release"
        original = getattr(script, name)

        def interrupt(*call):
            original(*call)
            raise KeyboardInterrupt

        monkeypatch.setattr(script, name, interrupt)
    before = snapshot(project)

    result = script.main(args)

    assert result == (130 if "interrupt" in failure or failure == "ctrl_c" else 1)
    assert snapshot(project) == before
    assert ignored.read_text("utf-8") == "keep"


def wrap(monkeypatch, script, name, before):
    """Run an action just before a step of the release, like a user working meanwhile."""
    original = getattr(script, name)

    def step(*call):
        before()
        return original(*call)

    monkeypatch.setattr(script, name, step)


def fail():
    raise subprocess.CalledProcessError(1, "step")


def test_failed_restore_names_the_commit(project, monkeypatch, capsys):
    commit(project, "fix: x")
    head = git(project, "rev-parse", "HEAD")
    script = load_script(project)

    def lock_and_fail():
        (project / ".git/index.lock").touch()
        fail()

    wrap(monkeypatch, script, "tag_release", lock_and_fail)

    assert release(project, script=script) == 1

    error = capsys.readouterr().err
    assert "Restoring failed" in error and head in error


def test_tag_made_while_the_question_was_open_is_kept(project, monkeypatch, capsys):
    commit(project, "fix: x")
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)

    def tag_and_agree(prompt=""):
        if "?" not in prompt:
            return ""
        git(project, "tag", "0.1.0", "HEAD~1")
        return "y"

    monkeypatch.setattr("builtins.input", tag_and_agree)
    head = git(project, "rev-parse", "HEAD")

    assert load_script(project).main(["--skip-checks"]) == 1

    assert "already exists" in capsys.readouterr().err
    assert git(project, "rev-parse", "0.1.0") == git(project, "rev-parse", "HEAD~1")
    assert git(project, "rev-parse", "HEAD") == head
    assert git(project, "status", "--porcelain") == ""


def test_tag_made_during_the_release_is_kept(project, monkeypatch):
    commit(project, "fix: x")
    other = git(project, "rev-parse", "HEAD~1")
    script = load_script(project)
    wrap(monkeypatch, script, "write_changelog", lambda: git(project, "tag", "0.1.0", other))
    head = git(project, "rev-parse", "HEAD")

    assert release(project, script=script) == 1

    assert git(project, "rev-parse", "0.1.0") == other
    assert git(project, "rev-parse", "HEAD") == head
    assert git(project, "status", "--porcelain") == ""


def test_edit_during_a_failing_hook_survives(project, capsys):
    commit(project, "fix: x")
    head = git(project, "rev-parse", "HEAD")
    write_hook(project, "pre-commit", "echo mine >> README.md; exit 1")

    assert release(project) == 1

    assert (project / "README.md").read_text("utf-8").endswith("mine\n")
    assert git(project, "rev-parse", "HEAD") == head
    assert git(project, "status", "--porcelain") == "M README.md"
    error = capsys.readouterr().err
    assert "README.md" in error and "as it was before" not in error


def test_commit_of_the_user_survives(project, monkeypatch, capsys):
    commit(project, "fix: x")
    head = git(project, "rev-parse", "HEAD")
    script = load_script(project)

    def commit_and_fail():
        commit(project, "docs: mine", {"notes.txt": "mine"})
        fail()

    wrap(monkeypatch, script, "tag_release", commit_and_fail)

    assert release(project, script=script) == 1

    assert git(project, "log", "-2", "--format=%s") == "docs: mine\nchore(release): 0.1.0"
    assert git(project, "status", "--porcelain") == ""
    error = capsys.readouterr().err
    assert "Nothing was undone" in error and "docs: mine" in error
    assert head in error and "CHANGELOG.md" in error


def test_commit_of_the_user_instead_of_the_release_survives(project, monkeypatch):
    commit(project, "fix: x")
    script = load_script(project)

    def commit_and_fail():
        git(project, "commit", "--allow-empty", "-m", "docs: mine")
        fail()

    wrap(monkeypatch, script, "commit_release", commit_and_fail)

    assert release(project, script=script) == 1

    assert git(project, "log", "-1", "--format=%s") == "docs: mine"
    assert "version: 0.1.0" in (project / "galaxy.yml").read_text("utf-8")


def test_other_branch_is_left_alone(project, monkeypatch, capsys):
    commit(project, "fix: x")
    head = git(project, "rev-parse", "HEAD")
    script = load_script(project)

    def switch_and_fail():
        git(project, "switch", "--create", "other", "HEAD~1")
        fail()

    wrap(monkeypatch, script, "tag_release", switch_and_fail)

    assert release(project, script=script) == 1

    assert git(project, "rev-parse", "other") == head
    assert git(project, "symbolic-ref", "--short", "HEAD") == "other"
    assert git(project, "log", "-1", "--format=%s", "main") == "chore(release): 0.1.0"
    assert "not main" in capsys.readouterr().err


def test_release_commits_only_its_own_files(project, monkeypatch):
    commit(project, "fix: x")
    script = load_script(project)

    def stage_work():
        (project / "notes.txt").write_text("mine", encoding="utf-8")
        git(project, "add", "notes.txt")

    wrap(monkeypatch, script, "commit_release", stage_work)

    assert release(project, script=script) == 0

    assert "notes.txt" not in git(project, "show", "--name-only", "--format=", "HEAD")
    assert git(project, "status", "--porcelain") == "A  notes.txt"


def test_dirty_submodule_is_not_clean(project, capsys):
    library = project.parent / "library"
    git(project.parent, "init", str(library))
    commit(library, "feat: library", {"file.txt": "a"})
    git(project, "-c", "protocol.file.allow=always", "submodule", "add", str(library), "lib")
    commit(project, "fix: add submodule")
    (project / "lib/file.txt").write_text("changed", encoding="utf-8")
    git(project, "config", "diff.ignoreSubmodules", "all")

    assert release(project) == 1

    assert "not clean" in capsys.readouterr().err


def test_release_is_announced_before_the_archive(project_without_ci, monkeypatch, capsys):
    commit(project_without_ci, "fix: x")
    script = load_script(project_without_ci)

    def interrupt(*call):
        raise KeyboardInterrupt

    monkeypatch.setattr(script, "build_archive", interrupt)

    assert release(project_without_ci, script=script) == 130

    output = capsys.readouterr().out
    assert "Released 0.1.0" in output
    assert "git push --atomic origin main 0.1.0" in output
    assert git(project_without_ci, "describe") == "0.1.0"


@pytest.mark.parametrize("args", [["--yes"], ["--dry-run"]])
def test_suggested_version_is_checked_before_the_checks(project, capsys, args):
    commit(project, "fix: x")
    git(project, "switch", "-c", "side")
    commit(project, "fix: side")
    git(project, "tag", "0.1.0")
    git(project, "switch", "main")
    script = load_script(project)
    ran = project.parent / "ran"
    script.CHECKS_COMMAND = ("touch", str(ran))

    assert script.main(args) == 1

    assert "already exists" in capsys.readouterr().err
    assert not ran.exists()


def start_release_that_hangs_in_a_hook(project, **output):
    started = project.parent / "started"
    write_hook(project, "pre-commit", f"touch '{started}'; sleep 30")
    process = subprocess.Popen(
        [sys.executable, "-B", "scripts/release.py", "--skip-checks", "--yes"],
        cwd=project,
        start_new_session=True,
        **output,
    )
    wait_for(started.exists)
    return process


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGHUP])
def test_termination_restores_state(project, signum):
    commit(project, "fix: x")
    before = snapshot(project)
    process = start_release_that_hangs_in_a_hook(project)

    process.send_signal(signum)

    assert process.wait(timeout=20) == 128 + signum
    assert snapshot(project) == before
    assert not (project / ".git/index.lock").exists()


def test_closed_terminal_does_not_stop_the_restore(project):
    commit(project, "fix: x")
    before = snapshot(project)
    reader, writer = os.pipe()
    process = start_release_that_hangs_in_a_hook(project, stdout=writer, stderr=writer)
    os.close(writer)
    os.close(reader)

    process.send_signal(signal.SIGHUP)

    assert process.wait(timeout=20) != 0
    assert snapshot(project) == before


def test_signal_handlers_are_put_back(project):
    commit(project, "fix: x")
    handlers = [signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)]

    assert release(project) == 0

    assert handlers == [signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)]


def test_ctrl_c_in_a_commit_hook_restores_state(project):
    commit(project, "fix: x")
    started = project.parent / "started"
    write_hook(project, "pre-commit", f"touch '{started}'; sleep 30")
    before = snapshot(project)
    process = subprocess.Popen(
        [sys.executable, "-B", "scripts/release.py", "--skip-checks", "--yes"],
        cwd=project,
        start_new_session=True,
    )
    wait_for(started.exists)

    os.killpg(process.pid, signal.SIGINT)

    assert process.wait(timeout=20) == 130
    assert snapshot(project) == before


def wait_for(condition):
    end = time.monotonic() + 120
    while not condition():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.05)


def test_interactive_release(project, monkeypatch, capsys):
    commit(project, "fix: x")
    terminal(monkeypatch, "0.5.0", "y")

    assert load_script(project).main(["--skip-checks"]) == 0

    assert git(project, "describe") == "0.5.0"
    assert "Version [0.1.0]" in capsys.readouterr().out


def test_unusable_version_is_asked_again(project, monkeypatch, capsys):
    commit(project, "fix: x")
    assert release(project) == 0
    commit(project, "fix: y")
    # A tag on another branch takes the version without being the last release.
    git(project, "switch", "-c", "side")
    commit(project, "fix: side")
    git(project, "tag", "0.5.0")
    git(project, "switch", "main")
    script = load_script(project)
    checks = project.parent / "checks"
    script.CHECKS_COMMAND = ("sh", "-c", f"echo run >> '{checks}'")
    terminal(monkeypatch, "abc", "0.1.0", "0.5.0", "0.6.0", "y")

    assert script.main([]) == 0

    assert git(project, "describe") == "0.6.0"
    assert checks.read_text("utf-8") == "run\n"
    output = capsys.readouterr()
    assert "'abc' is not a version of the form X.Y.Z." in output.err
    assert "0.1.0 is not higher than the last release 0.1.0." in output.err
    assert "The tag 0.5.0 already exists." in output.err
    assert output.out.count("Version [0.1.1]") == 4


@pytest.mark.parametrize(
    "interrupt, code, message",
    [(EOFError(), 1, "\nAborted.\n"), (KeyboardInterrupt(), 130, "\nInterrupted.\n")],
)
def test_version_prompt_can_be_left(project, monkeypatch, capsys, interrupt, code, message):
    commit(project, "fix: x")
    before = snapshot(project)
    terminal(monkeypatch, "abc", interrupt)

    assert load_script(project).main(["--skip-checks"]) == code

    assert capsys.readouterr().err.endswith(message)
    assert snapshot(project) == before


def test_unusable_version_option_fails_at_once(project, monkeypatch, capsys):
    commit(project, "fix: x")
    # No answers: a question would fail the test.
    terminal(monkeypatch)

    assert load_script(project).main(["--skip-checks", "--version", "abc"]) == 1

    assert "'abc' is not a version" in capsys.readouterr().err


def test_without_a_terminal_a_hint_is_shown(project, monkeypatch, capsys):
    commit(project, "fix: x")
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False, raising=False)
    before = snapshot(project)

    assert load_script(project).main(["--skip-checks"]) == 1

    assert "--yes" in capsys.readouterr().err
    assert snapshot(project) == before


def test_edits_made_during_the_questions_are_kept(project, monkeypatch, capsys):
    commit(project, "fix: x")
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)

    def edit_and_agree(prompt=""):
        (project / "notes.txt").write_text("work", encoding="utf-8")
        return "y" if "?" in prompt else ""

    monkeypatch.setattr("builtins.input", edit_and_agree)

    assert load_script(project).main(["--skip-checks"]) == 1

    assert "not clean" in capsys.readouterr().err
    assert (project / "notes.txt").read_text("utf-8") == "work"
    assert git(project, "tag") == ""


def test_checks_modifying_files_abort(project, capsys):
    commit(project, "fix: x")
    script = load_script(project)
    script.CHECKS_COMMAND = (sys.executable, "-c", "open('README.md', 'a').write('fixed')")

    assert script.main(["--yes"]) == 1

    assert "Commit" in capsys.readouterr().err
    assert (project / "README.md").read_text("utf-8").endswith("fixed")
    assert git(project, "tag") == ""


@pytest.mark.parametrize("code, result", [(0, 0), (1, 1)])
def test_checks_run_before_the_release(project, capsys, code, result):
    commit(project, "fix: x")
    script = load_script(project)
    script.CHECKS_COMMAND = (sys.executable, "-c", f"raise SystemExit({code})")

    assert script.main(["--yes"]) == result

    assert bool(git(project, "tag")) == (code == 0)
    assert "-e molecule" in capsys.readouterr().out


def test_checks_do_not_see_the_release_session(project, monkeypatch):
    commit(project, "fix: x")
    monkeypatch.setenv("NOXSESSION", "release")
    monkeypatch.setenv("VIRTUAL_ENV", sys.prefix)
    script = load_script(project)
    code = (
        "import os, sys\n"
        "inside = os.path.join(sys.argv[1], 'bin') in os.environ['PATH'].split(os.pathsep)\n"
        "sys.exit(inside or 'NOXSESSION' in os.environ or 'VIRTUAL_ENV' in os.environ)"
    )
    script.CHECKS_COMMAND = (sys.executable, "-c", code, sys.prefix)

    assert script.main(["--yes"]) == 0


def test_never_pushes(project, capsys):
    remote = project.parent / "remote.git"
    git(project.parent, "init", "--bare", str(remote))
    git(project, "remote", "add", "origin", str(remote))
    commit(project, "fix: x")
    git(project, "config", "push.followTags", "true")
    refs = git(remote, "for-each-ref")

    assert release(project) == 0

    assert git(remote, "for-each-ref") == refs
    lines = capsys.readouterr().out.strip().splitlines()
    assert lines[-2] == "Released 0.1.0"
    assert "git push --atomic origin main 0.1.0" in lines[-1]


def test_archive_without_ci(project_without_ci, monkeypatch, tmp_path):
    # A home of its own: other tests change the real one while this one runs.
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("ANSIBLE_HOME", raising=False)
    # A fragment, so that antsibull-changelog lints as well.
    commit(project_without_ci, "fix: x", {"changelogs/fragments/x.yml": "bugfixes: [y]\n"})

    assert release(project_without_ci) == 0

    with tarfile.open(project_without_ci / "dist" / "acme-web-0.1.0.tar.gz") as archive:
        names = archive.getnames()
    assert not [name for name in names if "plugin-cache" in name or name.startswith("scripts")]
    assert git(project_without_ci, "status", "--porcelain") == ""
    assert not (home / ".ansible").exists()
    assert not (home / ".ansible_async").exists()


def test_script_runs_from_any_directory(project, tmp_path):
    commit(project, "fix: x")

    result = subprocess.run(
        [sys.executable, "-B", str(project / "scripts" / "release.py"), "--dry-run"],
        cwd=tmp_path,
        check=False,
        capture_output=True,
        encoding="utf-8",
    )

    assert result.returncode == 0, result.stderr
    assert "Release 0.1.0" in result.stdout


def test_no_archive_with_ci(project):
    commit(project, "fix: x")

    assert release(project) == 0

    assert not (project / "dist").exists()


def test_failed_archive_keeps_the_release(project_without_ci, capsys):
    commit(project_without_ci, "fix: x")
    (project_without_ci / ".git/info").mkdir(exist_ok=True)
    (project_without_ci / ".git/info/exclude").write_text("dist\n", encoding="utf-8")
    (project_without_ci / "dist").write_text("in the way", encoding="utf-8")

    assert release(project_without_ci) == 1

    output = capsys.readouterr()
    assert "archive" in output.err
    assert "git push --atomic origin main 0.1.0" in output.out
    assert git(project_without_ci, "describe") == "0.1.0"
    assert git(project_without_ci, "log", "-1", "--format=%s") == "chore(release): 0.1.0"


def nox_environment():
    return {k: v for k, v in os.environ.items() if k not in ("CI", "TF_BUILD", "VIRTUAL_ENV")}


def test_nox_session_asks_at_the_terminal(project):
    commit(project, "fix: x")
    controller, terminal_end = pty.openpty()
    process = subprocess.Popen(
        ["uv", "run", "noxfile.py", "-e", "release", "--", "--skip-checks"],
        cwd=project,
        env=nox_environment(),
        stdin=terminal_end,
        stdout=terminal_end,
        stderr=terminal_end,
        start_new_session=True,
    )
    os.close(terminal_end)
    output = bytearray()

    def read_until(text):
        while text not in output:
            output.extend(os.read(controller, 1024))

    read_until(b"Version [0.1.0]")
    os.write(controller, b"\n")
    read_until(b"[y/N]")
    os.write(controller, b"y\n")
    read_until(b"git push --atomic origin main 0.1.0")
    read_until(b"successful")

    assert process.wait(timeout=60) == 0
    os.close(controller)
    assert git(project, "describe") == "0.1.0"


def test_ctrl_c_in_the_nox_session_restores_state(project):
    commit(project, "fix: x")
    started = project.parent / "started"
    write_hook(project, "pre-commit", f"touch '{started}'; sleep 30")
    before = snapshot(project)
    # A git whose first command of the restore is slow: nox has to wait for the script.
    tools = project.parent / "tools"
    tools.mkdir()
    wrapper = tools / "git"
    wrapper.write_text(
        "#!/bin/sh\n"
        'case "$*" in "rev-parse --verify --quiet refs/tags/"*) sleep 2 ;; esac\n'
        f'exec {shutil.which("git")} "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    env = nox_environment()
    env["PATH"] = f"{tools}{os.pathsep}{env['PATH']}"
    process = subprocess.Popen(
        ["uv", "run", "noxfile.py", "-e", "release", "--", "--skip-checks", "--yes"],
        cwd=project,
        env=env,
        start_new_session=True,
    )
    wait_for(started.exists)

    os.killpg(process.pid, signal.SIGINT)

    assert process.wait(timeout=60) != 0
    assert snapshot(project) == before
