"""Tests for how the release script reads commits and collection objects."""

import importlib.util
import sys
from pathlib import Path

import pytest
from antsibull_changelog.changes import _filter_version_exact
from conftest import git

SCRIPT = (
    Path(__file__).resolve().parent.parent
    / "{{ cookiecutter.namespace }}.{{ cookiecutter.name }}"
    / "scripts"
    / "release_logic.py"
)


@pytest.fixture(scope="module")
def release():
    """Import the module from the template without leaving a bytecode cache in it."""
    spec = importlib.util.spec_from_file_location("release_logic", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sys, "dont_write_bytecode", True)
        # dataclass looks up the module of a class while it is being created.
        patch.setitem(sys.modules, spec.name, module)
        spec.loader.exec_module(module)
    return module


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "repo"
    path.mkdir()
    git(path, "init")
    return path


def write(repo, name, content=""):
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def commit(repo, subject, files=None, *, body=""):
    for name, content in (files or {}).items():
        write(repo, name, content)
    git(repo, "add", "-A")
    messages = ["-m", subject, *(["-m", body] if body else [])]
    git(repo, "commit", "--allow-empty", *messages)
    return git(repo, "rev-parse", "HEAD")


def python_docs(version_added=None):
    version = "" if version_added is None else f"version_added: {version_added}\n"
    return f'DOCUMENTATION = r"""\n---\nshort_description: Something\n{version}"""\n'


def sidecar(version_added):
    return f"DOCUMENTATION:\n  short_description: Something\n  version_added: {version_added}\n"


def argument_specs(version_added=None, entry_point="main"):
    version = "" if version_added is None else f"    version_added: {version_added}\n"
    return f"argument_specs:\n  {entry_point}:\n    short_description: Something\n{version}"


def make_commit(release, subject, body="", added=()):
    return release.Commit(sha="0" * 40, subject=subject, body=body, added=added)


def collect(release, repo, version, since=None):
    commits = release.read_commits(repo, since)
    return release.collect_changes(commits, release.new_objects(repo, since), version)


@pytest.mark.parametrize(
    "subject, body, expected",
    [
        ("feat: add tls", "", ("minor_changes", "add tls")),
        ("feat(nginx): add tls", "", ("minor_changes", "nginx - add tls")),
        ("fix: handle `a: b` # c", "", ("bugfixes", "handle `a: b` # c")),
        ("feat!: drop x", "", ("breaking_changes", "drop x")),
        ("refactor(api)!: rename", "", ("breaking_changes", "api - rename")),
        ("fix: y", "text\n\nBREAKING CHANGE: z is gone", ("breaking_changes", "z is gone")),
        ("chore: x", "", None),
        ("docs: x", "", None),
        ("update stuff", "", None),
        ("FEAT: add tls", "", ("minor_changes", "add tls")),
        ("Fix(api): y", "", ("bugfixes", "api - y")),
        ("feat:add tls", "", None),
        ("update stuff", "BREAKING CHANGE: z is gone", None),
        ("chore: x", "BREAKING-CHANGE: z is gone", ("breaking_changes", "z is gone")),
        ("fix(api): y", "BREAKING CHANGE: z is gone", ("breaking_changes", "api - z is gone")),
        (
            "fix: y",
            "BREAKING CHANGE: z is gone,\nuse w instead.\n\nSecond paragraph.\nRefs: #1\nmore",
            ("breaking_changes", "z is gone, use w instead. Second paragraph."),
        ),
        (
            "fix: y",
            "BREAKING CHANGE: z is gone\r\nCloses #12",
            ("breaking_changes", "z is gone"),
        ),
        ("fix: y", "This is no BREAKING CHANGE: really", ("bugfixes", "y")),
        ("feat!: drop x", "BREAKING CHANGE:", ("breaking_changes", "drop x")),
    ],
)
def test_parse_commit(release, subject, body, expected):
    change = release.parse_commit(make_commit(release, subject, body))

    assert change == (None if expected is None else release.Change(*expected))


@pytest.mark.parametrize(
    "subject, expected",
    [
        ("feat: x", True),
        ("chore: x", True),
        ("docs(readme): x", True),
        ("Build!: x", True),
        ("feat:x", False),
        ("update stuff", False),
        ('Revert "feat: x"', False),
    ],
)
def test_is_conventional(release, subject, expected):
    assert release.is_conventional(make_commit(release, subject)) is expected


@pytest.mark.parametrize(
    "current, last, sections, new, expected",
    [
        ("0.1.0", None, {"breaking_changes"}, False, "0.1.0"),
        ("1.2.0", "1.2.0", {"bugfixes"}, False, "1.2.1"),
        ("1.2.0", "1.2.0", {"security_fixes"}, False, "1.2.1"),
        ("1.2.0", "1.2.0", {"bugfixes", "minor_changes"}, False, "1.3.0"),
        ("1.2.0", "1.2.0", {"major_changes"}, False, "1.3.0"),
        ("1.2.0", "1.2.0", {"deprecated_features"}, False, "1.3.0"),
        ("1.2.0", "1.2.0", {"bugfixes"}, True, "1.3.0"),
        ("1.2.0", "1.2.0", {"breaking_changes"}, False, "2.0.0"),
        ("1.2.0", "1.2.0", {"removed_features"}, False, "2.0.0"),
        ("0.4.1", "0.4.1", {"breaking_changes"}, False, "0.5.0"),
        ("1.9.9", "1.9.9", {"bugfixes"}, False, "1.9.10"),
        ("3.0.0", "1.2.0", {"bugfixes"}, False, "3.0.0"),
        ("1.10.0", "1.9.0", {"bugfixes"}, False, "1.10.0"),
        ("1.0.0", "1.2.0", {"bugfixes"}, False, "1.2.1"),
        ("2.0.0-rc1", "1.2.0", {"bugfixes"}, False, "1.2.1"),
        ("9.0.0.post1", "1.2.0", {"bugfixes"}, False, "1.2.1"),
    ],
)
def test_suggest_version(release, current, last, sections, new, expected):
    assert release.suggest_version(current, last, sections, new) == expected


def test_last_release_ignores_other_tags(release, repo):
    assert release.last_release(repo) is None
    commit(repo, "chore: start")
    assert release.last_release(repo) is None
    for tag in ("nightly", "v2-test", "v3.0.0", "4.0.0-rc1"):
        git(repo, "tag", tag)
    assert release.last_release(repo) is None
    git(repo, "tag", "0.1.0")
    assert release.last_release(repo) == "0.1.0"


def test_last_release_is_the_highest_version_reachable_from_head(release, repo):
    commit(repo, "chore: start")
    git(repo, "tag", "0.9.0")
    git(repo, "tag", "-a", "0.10.0", "-m", "0.10.0")
    git(repo, "switch", "-c", "other")
    commit(repo, "chore: elsewhere")
    git(repo, "tag", "2.0.0")
    git(repo, "switch", "main")

    assert release.last_release(repo) == "0.10.0"


def test_read_commits_without_any_commit(release, repo):
    assert release.read_commits(repo, None) == []
    assert release.new_objects(repo, None) == []


def test_read_commits_since_tag_oldest_first_without_merges(release, repo):
    commit(repo, "chore: released", {"old": "1"})
    git(repo, "tag", "1.0.0")
    git(repo, "switch", "-c", "topic")
    commit(repo, "feat: on a branch", {"topic": "1"})
    git(repo, "switch", "main")
    first = commit(repo, "fix: first", {"a": "1"}, body="Line one.\n\nLine two.")
    git(repo, "merge", "--no-ff", "topic", "-m", "Merge topic")

    commits = release.read_commits(repo, "1.0.0")

    assert sorted(c.subject for c in commits) == ["feat: on a branch", "fix: first"]
    fix = next(c for c in commits if c.sha == first)
    assert fix.body.strip() == "Line one.\n\nLine two."
    assert fix.added == ("a",)
    commit(repo, "fix: last")
    subjects = [c.subject for c in release.read_commits(repo, None)]
    assert subjects[0] == "chore: released"
    assert subjects[-1] == "fix: last"


def test_read_commits_lists_added_files_only(release, repo):
    names = ['quo"te.txt', "späce name.txt", "new\nline.txt", "tab\there.txt", "dir/nested.txt"]
    commit(repo, "chore: add", {name: f"content of {name}" for name in names})
    git(repo, "mv", "späce name.txt", "renamed.txt")
    commit(repo, "chore: rename")
    commit(repo, "chore: modify", {"renamed.txt": "changed"})

    added = [c.added for c in release.read_commits(repo, None)]

    assert sorted(added[0]) == sorted(names)
    assert added[1:] == [(), ()]


def test_commit_with_own_fragment_is_skipped(release, repo):
    commit(repo, "feat: described by hand", {"changelogs/fragments/tls.yml": "minor_changes: [x]"})
    commit(repo, "fix: only a placeholder", {"changelogs/fragments/.gitkeep": ""})

    assert collect(release, repo, "1.0.0") == {"bugfixes": ["only a placeholder"]}


def test_changes_are_grouped_by_section_in_commit_order(release, repo):
    for subject in ("fix: one", "feat: two", "docs: three", "not conventional", "fix: four"):
        commit(repo, subject)

    assert collect(release, repo, "1.0.0") == {
        "bugfixes": ["one", "four"],
        "minor_changes": ["two"],
    }


def test_new_module_is_listed_once(release, repo):
    commit(repo, "feat: add foo module", {"plugins/modules/foo.py": python_docs("0.2.0")})

    assert collect(release, repo, "0.2.0") == {}
    assert collect(release, repo, "0.3.0") == {"minor_changes": ["add foo module"]}


def test_feature_without_new_object_is_kept(release, repo):
    commit(repo, "chore: add module", {"plugins/modules/foo.py": python_docs("0.2.0")})
    commit(repo, "feat: extend foo", {"plugins/modules/foo.py": python_docs("0.2.0") + "# more\n"})

    assert collect(release, repo, "0.2.0") == {"minor_changes": ["extend foo"]}


@pytest.mark.parametrize(
    "files",
    [
        {"plugins/filter/f.py": "", "plugins/filter/f.yml": sidecar("0.2.0")},
        {"plugins/modules/win.ps1": "", "plugins/modules/win.yml": sidecar("0.2.0")},
        {"roles/web/meta/argument_specs.yml": argument_specs("0.2.0")},
    ],
    ids=["filter-with-sidecar", "sidecar-only", "role"],
)
def test_feature_commit_of_other_objects_is_dropped(release, repo, files):
    commit(repo, "feat: add it", files)

    assert collect(release, repo, "0.2.0") == {}


def test_fix_commit_with_new_module_is_kept(release, repo):
    commit(repo, "fix: add foo module", {"plugins/modules/foo.py": python_docs("0.2.0")})

    assert collect(release, repo, "0.2.0") == {"bugfixes": ["add foo module"]}


@pytest.mark.parametrize(
    "subject, body, text",
    [("feat!: add foo", "", "add foo"), ("feat: add foo", "BREAKING CHANGE: no bar", "no bar")],
)
def test_breaking_commit_with_new_module_is_kept(release, repo, subject, body, text):
    commit(repo, subject, {"plugins/modules/foo.py": python_docs("0.2.0")}, body=body)

    assert collect(release, repo, "0.2.0") == {"breaking_changes": [text]}


def test_new_objects(release, repo):
    commit(
        repo,
        "chore: released",
        {
            "plugins/modules/old.py": python_docs("0.1.0"),
            "plugins/modules/renamed_sidecar.py": "",
            "plugins/lookup/later_documented.py": "",
            "roles/old/meta/argument_specs.yml": argument_specs("0.1.0"),
        },
    )
    git(repo, "tag", "0.1.0")
    commit(
        repo,
        "chore: add objects",
        {
            "plugins/modules/foo.py": python_docs("0.2.0"),
            "plugins/modules/cloud/vm/server.py": python_docs('"0.2.0"'),
            "plugins/filter/to_x.py": "class FilterModule:\n    pass\n",
            "plugins/filter/to_x.yml": sidecar("0.2.0"),
            "plugins/test/is_x.py": python_docs("0.2.0"),
            "plugins/test/is_x.yaml": sidecar("9.9.9"),
            "extensions/eda/plugins/event_source/hook.py": python_docs("0.2.0"),
            "roles/web/meta/argument_specs.yml": argument_specs("0.2.0"),
            "roles/db/meta/argument_specs.yaml": argument_specs(),
            "roles/no_spec/tasks/main.yml": "[]\n",
            "roles/no_main/meta/argument_specs.yml": argument_specs("0.2.0", entry_point="other"),
            "roles/broken/meta/argument_specs.yml": "argument_specs: [\n",
            "plugins/modules/__init__.py": "",
            "plugins/module_utils/helper.py": python_docs("0.2.0"),
            "plugins/plugin_utils/helper.py": "",
            "plugins/action/foo.py": "",
            "plugins/doc_fragments/common.py": "",
            "plugins/modules/notes.txt": "",
            "plugins/README.md": "",
            "tests/data/plugins/modules/fake.py": "",
            "plugins/lookup/later_documented.yml": sidecar("0.2.0"),
        },
    )
    (repo / "plugins" / "modules" / "alias.py").symlink_to("foo.py")
    commit(repo, "chore: add alias")
    write(repo, "plugins/modules/untracked.py", python_docs("0.2.0"))

    objects = release.new_objects(repo, "0.1.0")

    assert {(o.path, o.name, o.version_added) for o in objects} == {
        ("plugins/modules/foo.py", "foo", "0.2.0"),
        ("plugins/modules/cloud/vm/server.py", "server", "0.2.0"),
        ("plugins/filter/to_x.py", "to_x", "0.2.0"),
        ("plugins/test/is_x.py", "is_x", "0.2.0"),
        ("extensions/eda/plugins/event_source/hook.py", "hook", "0.2.0"),
        ("roles/web/meta/argument_specs.yml", "web", "0.2.0"),
        ("roles/db/meta/argument_specs.yaml", "db", None),
    }
    assert len(objects) == 7
    everything = {o.name for o in release.new_objects(repo, None)}
    assert everything == {o.name for o in objects} | {"old", "renamed_sidecar", "later_documented"}


@pytest.mark.parametrize(
    "content, expected",
    [
        (python_docs("2.1"), "2.1"),
        (python_docs("2.10"), "2.1"),
        (python_docs('"2.10"'), "2.10"),
        (python_docs("'1.0.0'"), "1.0.0"),
        (python_docs("2"), "2"),
        (python_docs("null"), None),
        (python_docs(), None),
        ("DOCUMENTATION = '''\nversion_added: [\n'''\n", None),
        ("DOCUMENTATION = '- a list'\n", None),
        ("DOCUMENTATION = build()\n", None),
        ("def broken(:\n", None),
        ("\0", None),
        ("DOCUMENTATION = 'version_added: !!bool maybe'\n", None),
        ("DOCUMENTATION = 'version_added: !!timestamp soon'\n", None),
        ("DOCUMENTATION = 'version_added: !!int \"\"'\n", None),
        ("DOCUMENTATION = 'date: 2026-13-45'\n", None),
        ("", None),
    ],
)
def test_version_added_of_module(release, repo, content, expected):
    commit(repo, "chore: add", {"plugins/modules/foo.py": content})

    assert [o.version_added for o in release.new_objects(repo, None)] == [expected]


def test_unreadable_files_have_no_version(release, repo):
    (repo / "plugins" / "modules").mkdir(parents=True)
    (repo / "plugins" / "modules" / "binary.py").write_bytes(b"\xff\xfe")
    commit(repo, "chore: add", {"plugins/modules/gone.py": python_docs("1.0.0")})
    (repo / "plugins" / "modules" / "gone.py").unlink()

    assert [o.version_added for o in release.new_objects(repo, None)] == [None, None]


@pytest.mark.parametrize(
    "added, version, listed",
    [
        ("0.2.0", "0.2.0", True),
        ("0.2", "0.2.0", True),
        ("0.2.0", "0.3.0", False),
        (None, "0.2.0", False),
        ("", "0.2.0", False),
        ("1", "1.0.0", True),
        ("0.2", "0.20.0", False),
        ("1.0.0", "1.0.0-rc1", True),
        ("1.0.0", "1.0.0+build", True),
    ],
)
def test_is_listed(release, added, version, listed):
    obj = release.NewObject(path="plugins/modules/foo.py", name="foo", version_added=added)

    assert release.is_listed(obj, version) is listed
    assert _filter_version_exact(version, added) is listed


def test_role_with_yaml_suffix_is_not_listed(release, repo):
    """antsibull-changelog 0.38.0 only reads argument_specs.yml, so the commit must stay."""
    commit(repo, "feat: add db", {"roles/db/meta/argument_specs.yaml": argument_specs("0.2.0")})

    objects = release.new_objects(repo, None)

    assert [(o.name, o.version_added) for o in objects] == [("db", "0.2.0")]
    assert not release.is_listed(objects[0], "0.2.0")
    assert collect(release, repo, "0.2.0") == {"minor_changes": ["add db"]}


@pytest.mark.parametrize(
    "version_added, expected",
    [("2.10", {"minor_changes": ["add foo module"]}), ('"2.10"', {})],
    ids=["unquoted", "quoted"],
)
def test_version_added_counts_as_antsibull_reads_it(release, repo, version_added, expected):
    """Unquoted, 2.10 is the number 2.1, so antsibull-changelog does not list the module."""
    commit(repo, "feat: add foo module", {"plugins/modules/foo.py": python_docs(version_added)})

    assert collect(release, repo, "2.10.0") == expected


@pytest.mark.parametrize("released", [True, False], ids=["one-released", "both-new"])
def test_module_with_a_base_name_used_twice_is_not_listed(release, repo, released):
    """antsibull-changelog keys modules by base name, so one of them would go missing."""
    commit(repo, "chore: net", {"plugins/modules/net/info.py": python_docs("0.2.0")})
    since = None
    if released:
        git(repo, "tag", "0.1.0")
        since = "0.1.0"
    commit(repo, "feat: add vm info", {"plugins/modules/vm/info.py": python_docs("0.2.0")})

    objects = release.new_objects(repo, since)

    assert not any(release.is_listed(obj, "0.2.0") for obj in objects)
    assert "add vm info" in collect(release, repo, "0.2.0", since)["minor_changes"]


def test_plugins_with_a_base_name_used_twice_are_listed(release, repo):
    files = {
        "plugins/lookup/a/info.py": python_docs("0.2.0"),
        "plugins/lookup/b/info.py": python_docs("0.2.0"),
        "plugins/modules/info.py": python_docs("0.2.0"),
    }
    commit(repo, "feat: add info", files)

    assert collect(release, repo, "0.2.0") == {}


@pytest.mark.parametrize(
    "name, listed",
    [
        ("plugins/lookup/x.yml", False),
        ("plugins/inventory/x.yaml", False),
        ("extensions/eda/plugins/event_source/x.yml", False),
        ("plugins/modules/x.yml", True),
        ("plugins/filter/x.yml", True),
        ("plugins/test/x.yml", True),
    ],
)
def test_sidecar_without_python_file(release, repo, name, listed):
    commit(repo, "feat: add x", {name: sidecar("0.2.0")})

    assert collect(release, repo, "0.2.0") == ({} if listed else {"minor_changes": ["add x"]})


@pytest.mark.parametrize(
    "name, skipped",
    [
        ("changelogs/fragments/tls.yml", True),
        ("changelogs/fragments/tls.yaml", True),
        ("changelogs/fragments/tls.md", False),
        ("changelogs/fragments/tls.ym", False),
        ("changelogs/fragments/tls.YML", False),
        ("changelogs/fragments/.tls.yml", False),
        ("changelogs/fragments/sub/tls.yml", False),
    ],
)
def test_only_fragments_that_antsibull_reads_replace_the_commit(release, repo, name, skipped):
    commit(repo, "fix: tls", {name: "bugfixes: [tls]\n"})

    assert collect(release, repo, "1.0.0") == ({} if skipped else {"bugfixes": ["tls"]})


@pytest.mark.parametrize(
    "message, subject, expected",
    [
        ("fix: y\nBREAKING CHANGE: z is gone", "fix: y", ("breaking_changes", "z is gone")),
        ("feat: y\nBREAKING-CHANGE: z\nis gone", "feat: y", ("breaking_changes", "z is gone")),
        ("fix: y\n\nSome text.", "fix: y", ("bugfixes", "y")),
    ],
)
def test_subject_is_the_first_line_of_the_message(release, repo, message, subject, expected):
    commit(repo, message)

    [read] = release.read_commits(repo, None)

    assert read.subject == subject
    assert release.parse_commit(read) == release.Change(*expected)


@pytest.mark.parametrize(
    "message, subject, body",
    [
        ("fix: keep the\nwhole subject", "fix: keep the whole subject", ""),
        ("fix: keep the\n  whole\nsubject\n\nA body.", "fix: keep the whole subject", "A body."),
        (
            "fix: keep the\nwhole subject\nBREAKING CHANGE: z",
            "fix: keep the whole subject",
            "BREAKING CHANGE: z",
        ),
        (
            "fix: keep the\nwhole subject\n \nA body.\n\nMore.",
            "fix: keep the whole subject",
            "A body.\n\nMore.",
        ),
    ],
)
def test_wrapped_subject_is_joined(release, repo, message, subject, body):
    git(repo, "commit", "--allow-empty", "--cleanup=verbatim", "-m", message)

    [read] = release.read_commits(repo, None)

    assert (read.subject, read.body) == (subject, body)
