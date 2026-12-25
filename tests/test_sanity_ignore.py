"""Tests for the maintenance of the GPL exceptions for ansible-test sanity."""

import importlib.util
import sys

import pytest
from conftest import add_module, run_nox

SCRIPT = "scripts/update_sanity_ignore.py"
RULE = "validate-modules:missing-gplv3-license"
ENTRY = f"plugins/modules/greeting.py {RULE}"
VERSIONS = ("2.21", "2.22")


def load_script(project):
    """Import the script of a generated project without leaving a bytecode cache."""
    spec = importlib.util.spec_from_file_location("update_sanity_ignore", project / SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(autouse=True)
def no_bytecode(monkeypatch):
    monkeypatch.setattr(sys, "dont_write_bytecode", True)


@pytest.fixture
def project(bake):
    return bake(license="MIT", min_ansible_version="2.21")


def update(project, *, check):
    return load_script(project).update(project, check=check)


def ignore_file(project, version):
    return project / "tests" / "sanity" / f"ignore-{version}.txt"


def read_ignore(project, version):
    return ignore_file(project, version).read_text(encoding="utf-8").splitlines()


def write_ignore(project, version, lines):
    ignore_file(project, version).parent.mkdir(parents=True, exist_ok=True)
    ignore_file(project, version).write_text("".join(f"{line}\n" for line in lines), "utf-8")


@pytest.mark.parametrize(
    "license_, shipped",
    [
        ("GPL-3.0-or-later", False),
        ("MIT", True),
        ("LGPL-3.0-or-later", True),
        ("AGPL-3.0-or-later", True),
        ("None", True),
    ],
)
def test_only_shipped_for_other_licenses(bake, license_, shipped):
    project = bake(license=license_)
    assert (project / SCRIPT).exists() is shipped


def test_adds_entry_for_every_supported_version(project):
    add_module(project)
    assert {p.name for p in update(project, check=False)} == {"ignore-2.21.txt", "ignore-2.22.txt"}
    for version in VERSIONS:
        assert read_ignore(project, version) == [ENTRY]
    assert update(project, check=False) == []


def test_finds_nested_modules_but_no_package_files(project):
    module = add_module(project)
    nested = module.parent / "cloud" / "server.py"
    nested.parent.mkdir()
    module.rename(nested)
    (module.parent / "__init__.py").write_text("", encoding="utf-8")
    (nested.parent / "__init__.py").write_text("", encoding="utf-8")
    update(project, check=False)
    assert read_ignore(project, "2.22") == [f"plugins/modules/cloud/server.py {RULE}"]


def test_symlinked_alias_needs_no_entry(project):
    module = add_module(project)
    (module.parent / "_hello.py").symlink_to(module.name)
    update(project, check=False)
    assert read_ignore(project, "2.22") == [ENTRY]


@pytest.mark.parametrize(
    "header",
    [
        "# GNU General Public License v3.0+",
        "# GNU General Public License as published ... either version 3 of the License",
    ],
)
def test_gpl_header_needs_no_entry(project, header):
    module = add_module(project)
    module.write_text(f"#!/usr/bin/python\n{header}\n", encoding="utf-8")
    assert update(project, check=False) == []
    assert not (project / "tests" / "sanity").exists()


@pytest.mark.parametrize(
    "text",
    [
        "#!/usr/bin/python\n# GNU Affero General Public License v3.0+\n",
        "#\n" * 20 + "# GNU General Public License v3.0+\n",
    ],
    ids=["other-gnu-license", "header-after-line-20"],
)
def test_missing_gpl_header_needs_entry(project, text):
    add_module(project).write_text(text, encoding="utf-8")
    update(project, check=False)
    assert read_ignore(project, "2.22") == [ENTRY]


def test_removes_stale_entry_and_keeps_user_lines(project):
    user_lines = ["plugins/modules/x.py import-3.9!skip", "a.py shebang # mine"]
    write_ignore(project, "2.22", [f"plugins/modules/gone.py {RULE}", *user_lines])
    update(project, check=False)
    assert read_ignore(project, "2.22") == user_lines


def test_keeps_hand_written_entries_the_script_cannot_generate(project):
    user_lines = [
        f"plugins/modules/win.ps1 {RULE}",
        f"plugins/modules/win.yml {RULE}",
        f"plugins/modules/__init__.py {RULE}",
        f"plugins/module_utils/helper.py {RULE}",
    ]
    write_ignore(project, "2.22", user_lines)
    assert ignore_file(project, "2.22") not in update(project, check=True)
    add_module(project)
    update(project, check=False)
    assert read_ignore(project, "2.22") == [*user_lines, ENTRY]


def test_keeps_blank_lines_and_comments(project):
    user_lines = ["# Exceptions of this collection", "", f"# plugins/modules/old.py {RULE}", "   "]
    write_ignore(project, "2.22", [*user_lines, f"plugins/modules/gone.py {RULE}"])
    update(project, check=False)
    assert read_ignore(project, "2.22") == user_lines


def test_leaves_unsupported_versions_alone(project):
    stale = [f"plugins/modules/gone.py {RULE}"]
    write_ignore(project, "2.20", stale)
    add_module(project)
    assert ignore_file(project, "2.20") not in update(project, check=False)
    assert read_ignore(project, "2.20") == stale


def test_commented_user_entry_is_kept_and_not_duplicated(project):
    add_module(project)
    write_ignore(project, "2.22", [f"{ENTRY} # reviewed"])
    assert ignore_file(project, "2.22") not in update(project, check=False)
    assert read_ignore(project, "2.22") == [f"{ENTRY} # reviewed"]


def test_empty_file_is_removed(project):
    module = add_module(project)
    update(project, check=False)
    module.unlink()
    assert len(update(project, check=False)) == len(VERSIONS)
    assert not any(ignore_file(project, version).exists() for version in VERSIONS)


def test_check_reports_without_writing(project):
    add_module(project)
    expected = [ignore_file(project, version) for version in VERSIONS]
    assert update(project, check=True) == expected
    assert not (project / "tests" / "sanity").exists()


def test_session_fails_in_ci_without_changing_files(bake):
    project = bake(license="MIT")
    add_module(project)

    result = run_nox(project, "-e", "sanity-ignore", ci=True)

    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    for version in ("2.20", "2.21", "2.22"):
        assert f"tests/sanity/ignore-{version}.txt" in output
    assert "uv run noxfile.py -e sanity-ignore" in output
    assert not (project / "tests" / "sanity").exists()


def test_session_updates_files_outside_ci(project):
    add_module(project)

    result = run_nox(project, "-e", "sanity-ignore")

    assert result.returncode == 0, result.stdout + result.stderr
    assert read_ignore(project, "2.22") == [ENTRY]


@pytest.mark.parametrize("args", [(), ("-e", "ansible-test-sanity-2.22")], ids=["default", "one"])
def test_session_is_selected_with_sanity(project, args):
    result = run_nox(project, "--list", *args)

    assert result.returncode == 0, result.stdout + result.stderr
    selected = [line.split()[1] for line in result.stdout.splitlines() if line.startswith("*")]
    assert "sanity-ignore" in selected
